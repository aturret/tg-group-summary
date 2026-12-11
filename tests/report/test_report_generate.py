from unittest.mock import MagicMock, patch

import tg_summary_core.report.report_generate as report_mod
from tg_summary_core.report.report_generate import (
    compress_if_too_long,
    generate_llm_response,
    generate_llm_response_and_send_to_telegram,
    get_daily_group_chat,
    get_prompt,
    send_to_telegram,
    split_telegram_text,
)
from tg_summary_core.report.report_generate import test_get_daily_report_multimodal as _multimodal_fn


class TestGetDailyGroupChat:
    @patch("tg_summary_core.report.report_generate.AWSClient")
    def test_items_reversed(self, mock_aws_cls):
        mock_client = MagicMock()
        mock_aws_cls.return_value = mock_client
        mock_client.get_recent_group_messages_by_day.return_value = [
            {"messageId": 1},
            {"messageId": 2},
            {"messageId": 3},
        ]
        result = get_daily_group_chat()
        assert result == [{"messageId": 3}, {"messageId": 2}, {"messageId": 1}]

    @patch("tg_summary_core.report.report_generate.AWSClient")
    def test_empty(self, mock_aws_cls):
        mock_client = MagicMock()
        mock_aws_cls.return_value = mock_client
        mock_client.get_recent_group_messages_by_day.return_value = []
        result = get_daily_group_chat()
        assert result == []

    @patch("tg_summary_core.report.report_generate.AWSClient")
    def test_with_timestamp(self, mock_aws_cls):
        mock_client = MagicMock()
        mock_aws_cls.return_value = mock_client
        mock_client.get_recent_group_messages_by_day.return_value = []
        get_daily_group_chat(timestamp=1700000000)
        mock_client.get_recent_group_messages_by_day.assert_called_once_with(
            chat_id=12345,
            recent_day=1,
            full_replied_message=True,
            full_media_url=True,
            end_timestamp=1700000000,
        )


class TestGetPrompt:
    @patch("tg_summary_core.report.report_generate.generate_telegram_message_daily_summary_prompt")
    def test_calls_with_settings(self, mock_gen):
        mock_gen.return_value = "prompt text"
        result = get_prompt()
        mock_gen.assert_called_once_with("TestChat", "", "", analyze_media=True, end_timestamp=None)
        assert result == "prompt text"


class TestGenerateLlmResponse:
    @patch("tg_summary_core.report.report_generate.generate_gpt_response_by_gpt_parts")
    @patch("tg_summary_core.report.report_generate.generate_gpt_parts_by_group_messages")
    def test_gpt_routing(self, mock_parts, mock_response):
        mock_parts.return_value = [{"type": "input_text", "text": "data"}]
        mock_response.return_value = "<b>Summary</b>"
        result = generate_llm_response("prompt", [{"text": "msg"}], method="gpt")
        assert result == ["<b>Summary</b>"]
        mock_parts.assert_called_once()

    @patch("tg_summary_core.report.report_generate.generate_gemini_response")
    @patch("tg_summary_core.report.report_generate.fix_telegram_text")
    @patch("tg_summary_core.report.report_generate.generate_gemini_response_multiple_times")
    @patch("tg_summary_core.report.report_generate.generate_gemini_parts_by_group_messages")
    def test_gemini_routing(self, mock_parts, mock_multi, mock_fix, mock_gen_resp):
        mock_parts.return_value = ["part1"]
        mock_multi.return_value = ["raw response"]
        mock_fix.return_value = "fix prompt"
        mock_gen_resp.return_value = "<b>Fixed</b>"

        result = generate_llm_response("prompt", [{"text": "msg"}], method="gemini", num_calls=1)
        assert result == ["<b>Fixed</b>"]
        mock_fix.assert_called_once_with("raw response")


class TestSendToTelegram:
    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_success_first_try(self, mock_post, mock_sleep):
        mock_response = MagicMock()
        mock_response.json.return_value = {"ok": True}
        mock_post.return_value = mock_response

        send_to_telegram("<b>Summary</b>")
        assert mock_post.call_count == 1

    @patch("tg_summary_core.report.report_generate.generate_gemini_response")
    @patch("tg_summary_core.report.report_generate.fix_telegram_text")
    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_retry_on_failure(self, mock_post, mock_sleep, mock_fix, mock_gen):
        fail_resp = MagicMock()
        fail_resp.json.return_value = {"ok": False, "description": "bad format"}
        ok_resp = MagicMock()
        ok_resp.json.return_value = {"ok": True}
        mock_post.side_effect = [fail_resp, ok_resp]
        mock_fix.return_value = "fix prompt"
        mock_gen.return_value = "<b>Fixed</b>"

        send_to_telegram("<b>Bad</b>")
        assert mock_post.call_count == 2

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_max_retries(self, mock_post, mock_sleep):
        fail_resp = MagicMock()
        fail_resp.json.return_value = {"ok": False}
        mock_post.return_value = fail_resp

        with (
            patch("tg_summary_core.report.report_generate.generate_gemini_response", return_value="fixed"),
            patch("tg_summary_core.report.report_generate.fix_telegram_text", return_value="fix"),
        ):
            send_to_telegram("<b>Always fails</b>")
        assert mock_post.call_count == 5

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_exception_handling(self, mock_post, mock_sleep):
        mock_post.side_effect = [Exception("network"), MagicMock(json=MagicMock(return_value={"ok": True}))]
        send_to_telegram("<b>Test</b>")
        assert mock_post.call_count == 2

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_returns_true_and_logs_message_id(self, mock_post, mock_sleep, caplog):
        mock_post.return_value = MagicMock(
            status_code=200, json=MagicMock(return_value={"ok": True, "result": {"message_id": 42}})
        )
        with caplog.at_level("INFO", logger="main"):
            assert send_to_telegram("<b>Summary</b>") is True
        assert "message_id=42" in caplog.text
        assert mock_post.call_args.kwargs["data"]["chat_id"] == report_mod.settings.target_chat_id_full

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_returns_false_and_logs_description_after_max_retries(self, mock_post, mock_sleep, caplog):
        mock_post.return_value = MagicMock(
            status_code=400,
            json=MagicMock(return_value={"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}),
        )
        with (
            patch("tg_summary_core.report.report_generate.generate_gemini_response", return_value="fixed") as gen,
            patch("tg_summary_core.report.report_generate.fix_telegram_text", return_value="fix"),
            caplog.at_level("INFO", logger="main"),
        ):
            assert send_to_telegram("<b>x</b>") is False
        assert "chat not found" in caplog.text
        assert "failed after 5 attempts" in caplog.text
        # no pointless LLM fix after the final attempt
        assert gen.call_count == 4

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_logs_exception_and_returns_false(self, mock_post, mock_sleep, caplog):
        mock_post.side_effect = ConnectionError("network down")
        with caplog.at_level("INFO", logger="main"):
            assert send_to_telegram("<b>x</b>") is False
        assert mock_post.call_count == 5
        assert "network down" in caplog.text

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_logs_empty_text(self, mock_post, mock_sleep, caplog):
        mock_post.return_value = MagicMock(status_code=200, json=MagicMock(return_value={"ok": True}))
        with caplog.at_level("ERROR", logger="main"):
            send_to_telegram("")
        assert "text is empty" in caplog.text

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_bot_token_not_logged(self, mock_post, mock_sleep, caplog):
        mock_post.side_effect = ConnectionError("boom")
        with caplog.at_level("DEBUG", logger="main"):
            send_to_telegram("<b>x</b>")
        assert report_mod.settings.telegram_bot_token not in caplog.text


class TestCompressIfTooLong:
    def test_short_text_untouched(self):
        with patch("tg_summary_core.report.report_generate.generate_gemini_response") as gen:
            assert compress_if_too_long("short", max_length=10) == "short"
        gen.assert_not_called()

    def test_compresses_with_fast_model(self):
        with patch("tg_summary_core.report.report_generate.generate_gemini_response", return_value="ok") as gen:
            assert compress_if_too_long("x" * 20, max_length=10) == "ok"
        assert gen.call_count == 1
        assert gen.call_args.kwargs["model"] == report_mod.settings.default_gemini_fast_model

    def test_retries_until_short_enough(self):
        with patch(
            "tg_summary_core.report.report_generate.generate_gemini_response", side_effect=["y" * 15, "z" * 8]
        ) as gen:
            assert compress_if_too_long("x" * 20, max_length=10) == "z" * 8
        assert gen.call_count == 2

    def test_keeps_shortest_when_still_too_long(self):
        with patch("tg_summary_core.report.report_generate.generate_gemini_response", side_effect=["y" * 15, "z" * 18]):
            assert compress_if_too_long("x" * 20, max_length=10) == "y" * 15

    def test_ignores_gemini_error_strings(self):
        with patch(
            "tg_summary_core.report.report_generate.generate_gemini_response",
            return_value="An error occurred while processing the request.",
        ):
            assert compress_if_too_long("x" * 60, max_length=10) == "x" * 60


class TestSplitTelegramText:
    def test_short_text_single_chunk(self):
        assert split_telegram_text("abc", max_length=10) == ["abc"]

    def test_splits_at_blank_lines(self):
        text = "aaaa\n\nbbbb\n\ncccc"
        assert split_telegram_text(text, max_length=10) == ["aaaa\n\nbbbb", "cccc"]

    def test_splits_long_block_at_lines(self):
        text = "aaaa\nbbbb\ncccc"
        assert split_telegram_text(text, max_length=10) == ["aaaa\n\nbbbb", "cccc"]

    def test_hard_cuts_overlong_line(self):
        chunks = split_telegram_text("x" * 25, max_length=10)
        assert chunks == ["x" * 10, "x" * 10, "x" * 5]

    def test_all_chunks_within_limit_and_tags_intact(self):
        topic = '<a href="https://t.me/c/1/2"><b>Topic</b></a>\n• <b>Point</b>: ' + "内容" * 300
        text = "<b>Title</b>\n\n" + "\n\n".join([topic] * 10)
        chunks = split_telegram_text(text)
        assert len(chunks) > 1
        for chunk in chunks:
            assert len(chunk) <= 4096
            assert chunk.count("<b>") == chunk.count("</b>")
            assert chunk.count("<a ") == chunk.count("</a>")


class TestSendToTelegramLongText:
    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_compressed_text_is_sent(self, mock_post, mock_sleep):
        mock_post.return_value = MagicMock(status_code=200, json=MagicMock(return_value={"ok": True}))
        with patch("tg_summary_core.report.report_generate.generate_gemini_response", return_value="<b>short</b>"):
            assert send_to_telegram("a" * 5000) is True
        assert mock_post.call_count == 1
        assert mock_post.call_args.kwargs["data"]["text"] == "<b>short</b>"

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_splits_when_compression_fails(self, mock_post, mock_sleep):
        mock_post.return_value = MagicMock(status_code=200, json=MagicMock(return_value={"ok": True}))
        text = "a" * 3000 + "\n\n" + "b" * 3000
        with patch("tg_summary_core.report.report_generate.generate_gemini_response", return_value=text):
            assert send_to_telegram(text) is True
        sent = [c.kwargs["data"]["text"] for c in mock_post.call_args_list]
        assert sent == ["a" * 3000, "b" * 3000]

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_returns_false_if_any_chunk_fails(self, mock_post, mock_sleep):
        ok = MagicMock(status_code=200, json=MagicMock(return_value={"ok": True}))
        mock_post.side_effect = [ok] + [ConnectionError("down")] * 5
        text = "a" * 3000 + "\n\n" + "b" * 3000
        with patch("tg_summary_core.report.report_generate.generate_gemini_response", return_value=text):
            assert send_to_telegram(text) is False


class TestFormatFixFailure:
    ERROR_TEXT = "An error occurred while processing the request."

    @patch("tg_summary_core.report.report_generate.generate_gemini_response")
    @patch("tg_summary_core.report.report_generate.generate_gemini_response_multiple_times")
    @patch("tg_summary_core.report.report_generate.generate_gemini_parts_by_group_messages")
    def test_generate_keeps_raw_response_when_fix_fails(self, mock_parts, mock_multi, mock_gen):
        mock_parts.return_value = ["part1"]
        mock_multi.return_value = ["<b>raw</b>"]
        mock_gen.return_value = self.ERROR_TEXT
        assert generate_llm_response("prompt", [{"text": "msg"}], method="gemini") == ["<b>raw</b>"]

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_retry_never_sends_gemini_error_text(self, mock_post, mock_sleep):
        fail = MagicMock(status_code=400, json=MagicMock(return_value={"ok": False, "description": "can't parse"}))
        ok = MagicMock(status_code=200, json=MagicMock(return_value={"ok": True}))
        mock_post.side_effect = [fail, ok]
        with patch("tg_summary_core.report.report_generate.generate_gemini_response", return_value=self.ERROR_TEXT):
            assert send_to_telegram("<b>original</b>") is True
        sent = [c.kwargs["data"]["text"] for c in mock_post.call_args_list]
        assert sent == ["<b>original</b>", "<b>original</b>"]

    @patch("tg_summary_core.report.report_generate.time.sleep")
    @patch("tg_summary_core.report.report_generate.requests.post")
    def test_retry_uses_fixed_text_when_usable(self, mock_post, mock_sleep):
        fail = MagicMock(status_code=400, json=MagicMock(return_value={"ok": False, "description": "can't parse"}))
        ok = MagicMock(status_code=200, json=MagicMock(return_value={"ok": True}))
        mock_post.side_effect = [fail, ok]
        with patch("tg_summary_core.report.report_generate.generate_gemini_response", return_value="<b>fixed</b>"):
            assert send_to_telegram("<b>broken") is True
        assert mock_post.call_args_list[1].kwargs["data"]["text"] == "<b>fixed</b>"

    def test_is_usable_gemini_text(self):
        assert report_mod._is_usable_gemini_text("<b>ok</b>")
        assert not report_mod._is_usable_gemini_text("")
        assert not report_mod._is_usable_gemini_text(None)
        assert not report_mod._is_usable_gemini_text("AI response was empty.")
        assert not report_mod._is_usable_gemini_text("AI response was blocked or empty. Finish reason: SAFETY")
        assert not report_mod._is_usable_gemini_text(self.ERROR_TEXT)


class TestGenerateLlmResponseAndSendToTelegram:
    @patch("tg_summary_core.report.report_generate.send_to_telegram")
    @patch("tg_summary_core.report.report_generate.generate_llm_response")
    def test_sends_each_response(self, mock_gen, mock_send):
        mock_gen.return_value = ["resp1", "resp2"]
        generate_llm_response_and_send_to_telegram("prompt", [{"text": "msg"}])
        assert mock_send.call_count == 2
        mock_send.assert_any_call("resp1", model=None)
        mock_send.assert_any_call("resp2", model=None)


class TestGetDailyReportMultimodal:
    @patch("tg_summary_core.report.report_generate.generate_llm_response_and_send_to_telegram")
    @patch("tg_summary_core.report.report_generate.get_prompt")
    @patch("tg_summary_core.report.report_generate.get_daily_group_chat")
    def test_normal_mode(self, mock_chat, mock_prompt, mock_send):
        mock_chat.return_value = [{"text": "msg"}]
        mock_prompt.return_value = "prompt"
        _multimodal_fn(method="gemini", model="test-model", num_calls=2)
        mock_send.assert_called_once_with("prompt", [{"text": "msg"}], "gemini", "test-model", num_calls=2)

    @patch("tg_summary_core.report.report_generate.generate_llm_response_and_send_to_telegram")
    @patch("tg_summary_core.report.report_generate.get_prompt")
    @patch("tg_summary_core.report.report_generate.get_daily_group_chat")
    def test_test_mode(self, mock_chat, mock_prompt, mock_send):
        mock_chat.return_value = [{"text": "msg"}]
        mock_prompt.return_value = "prompt"
        _multimodal_fn(test_mode=True)
        # Should call for each model in test_list (2 models)
        assert mock_send.call_count == 2
