import time

import requests

from tg_summary_core.config import settings
from tg_summary_core.report.gemini import (
    generate_gemini_parts_by_group_messages,
    generate_gemini_response,
    generate_gemini_response_multiple_times,
)
from tg_summary_core.report.gpt import generate_gpt_parts_by_group_messages, generate_gpt_response_by_gpt_parts
from tg_summary_core.report.prompt import (
    SUMMARY_TARGET_LENGTH,
    compress_telegram_text,
    fix_telegram_text,
    generate_telegram_message_daily_summary_prompt,
)
from tg_summary_core.report.text_cat import convert_items_to_json_text
from tg_summary_core.utils.aws import AWSClient
from tg_summary_core.utils.common import get_logger

logger = get_logger("main")

# temp test
TEST_MODEL_1 = "gemini-3-pro-preview"
TEST_MODEL_2 = "gemini-2.5-pro"

test_list = [TEST_MODEL_1, TEST_MODEL_2]


def test_get_daily_report(method: str = "gpt", temperature: float = 0.5):
    aws_client = AWSClient()
    prompt = generate_telegram_message_daily_summary_prompt(
        settings.summary_chat_name, settings.declaration, settings.additional_prompt
    )
    logger.info("message history fetching...")
    items = aws_client.get_recent_group_messages_by_day(
        chat_id=settings.summary_chat_id, recent_day=1, full_replied_message=True
    )
    if not items:
        print("没有找到今日聊天记录。")
        return
    logger.info("message history fetched.")
    json_text = convert_items_to_json_text(items)
    summary_html_text = ""
    logger.info("AI summarization...")
    if method == "gpt":
        summary_html_text = generate_gpt_response_by_gpt_parts(json_text, prompt, temperature=temperature)
    elif method == "gemini":
        prompt = prompt + "\n" + json_text
        summary_html_text = generate_gemini_response(prompt)
    logger.info("AI summarization finished.")
    logger.info("sending to telegram...")
    print(summary_html_text)
    telegram_message_response = requests.post(
        f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
        data={"chat_id": settings.target_chat_id_full, "text": summary_html_text, "parse_mode": "HTML"},
    )
    print(telegram_message_response.json())


def get_daily_group_chat(timestamp: int = None) -> list[dict]:
    aws_client = AWSClient()
    print("message history fetching...")
    items = aws_client.get_recent_group_messages_by_day(
        chat_id=settings.summary_chat_id,
        recent_day=1,
        full_replied_message=True,
        full_media_url=True,
        end_timestamp=timestamp,
    )
    items.reverse()
    return items


def get_prompt(timestamp: int = None) -> str:
    prompt = generate_telegram_message_daily_summary_prompt(
        settings.summary_chat_name,
        settings.declaration,
        settings.additional_prompt,
        analyze_media=True,
        end_timestamp=timestamp,
    )
    print("prompt generated", prompt)
    return prompt


# Strings generate_gemini_response returns instead of raising on failure.
_GEMINI_ERROR_PREFIXES = ("AI response was", "An error occurred while processing the request")


def _is_usable_gemini_text(text: str | None) -> bool:
    """False if Gemini returned nothing or one of its failure placeholder strings."""
    return text is not None and text != "" and not text.startswith(_GEMINI_ERROR_PREFIXES)


def _fix_format_or_keep(text: str) -> str:
    """Ask the fast model to fix Telegram HTML formatting; keep the original text if that call fails."""
    fixed = generate_gemini_response(fix_telegram_text(text), model=settings.default_gemini_fast_model)
    if not _is_usable_gemini_text(fixed):
        logger.warning("format fix returned no usable text, keeping original: %r", fixed)
        return text
    return fixed


def generate_llm_response(
    prompt: str, items: list[dict], method: str = "gemini", model: str = None, num_calls: int = 1
) -> list[str]:
    summary_html_text_list = []
    if method == "gpt":
        gpt_parts = generate_gpt_parts_by_group_messages(items)
        summary_html_text_list.append(generate_gpt_response_by_gpt_parts(gpt_parts, prompt))
    elif method == "gemini":
        gemini_parts = generate_gemini_parts_by_group_messages(items)
        gemini_parts.append(prompt)
        gemini_response_list = generate_gemini_response_multiple_times(
            gemini_parts, model=model, num_calls=num_calls, temperature=0.5
        )
        for gemini_response in gemini_response_list:
            summary_html_text_list.append(_fix_format_or_keep(gemini_response))
            print(summary_html_text_list[-1])
    return summary_html_text_list


TELEGRAM_MAX_MESSAGE_LENGTH = 4096
TELEGRAM_SEND_MAX_ATTEMPTS = 5
COMPRESS_MAX_ATTEMPTS = 2


def compress_if_too_long(text: str, max_length: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> str:
    """If text is longer than max_length, ask the fast model to shorten it (up to COMPRESS_MAX_ATTEMPTS times).

    Returns the shortest valid version obtained; it may still exceed max_length.
    """
    if not text or len(text) <= max_length:
        return text
    best = text
    for attempt in range(1, COMPRESS_MAX_ATTEMPTS + 1):
        logger.info(
            "compress_if_too_long: attempt %s/%s, length %s > %s, compressing with %s",
            attempt,
            COMPRESS_MAX_ATTEMPTS,
            len(best),
            max_length,
            settings.default_gemini_fast_model,
        )
        compressed = generate_gemini_response(
            compress_telegram_text(best, SUMMARY_TARGET_LENGTH), model=settings.default_gemini_fast_model
        )
        if not _is_usable_gemini_text(compressed):
            logger.warning("compress_if_too_long: attempt %s returned no usable text: %r", attempt, compressed)
            continue
        logger.info("compress_if_too_long: attempt %s, length %s -> %s", attempt, len(best), len(compressed))
        if len(compressed) < len(best):
            best = compressed
        if len(best) <= max_length:
            return best
    logger.warning("compress_if_too_long: still %s characters after compression", len(best))
    return best


def split_telegram_text(text: str, max_length: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> list[str]:
    """Split text into chunks of at most max_length, breaking at blank lines, then at line breaks.

    The summary's HTML tags never span lines, so breaking at newlines keeps every chunk well-formed.
    A single line longer than max_length is cut hard as a last resort.
    """
    if len(text) <= max_length:
        return [text]

    pieces: list[str] = []
    for block in text.split("\n\n"):
        if len(block) <= max_length:
            pieces.append(block)
            continue
        for line in block.split("\n"):
            if len(line) <= max_length:
                pieces.append(line)
                continue
            logger.warning("split_telegram_text: line of %s characters cut hard; HTML may break", len(line))
            pieces.extend(line[i : i + max_length] for i in range(0, len(line), max_length))

    chunks: list[str] = []
    current = ""
    for piece in pieces:
        candidate = f"{current}\n\n{piece}" if current else piece
        if len(candidate) <= max_length:
            current = candidate
        else:
            chunks.append(current)
            current = piece
    if current:
        chunks.append(current)
    return [chunk for chunk in chunks if chunk.strip()]


def send_to_telegram(summary_html_text: str, model: str | None = None) -> bool:
    """Send an HTML summary to the target Telegram chat.

    Text over Telegram's limit is first compressed by the fast model; if it is still too long it is
    split into several messages. Returns True only if every message was accepted.
    """
    text = compress_if_too_long(summary_html_text)
    chunks = split_telegram_text(text) if text else [text]
    if len(chunks) > 1:
        logger.info("send_to_telegram: sending as %s messages, lengths=%s", len(chunks), [len(c) for c in chunks])
    results = [_send_single_message(chunk, model=model) for chunk in chunks]
    return all(results)


def _send_single_message(summary_html_text: str, model: str | None = None) -> bool:
    """Send one HTML message to the target Telegram chat, retrying up to 5 times.

    Returns True if Telegram accepted the message, False otherwise.
    """
    chat_id = settings.target_chat_id_full
    logger.info(
        "send_to_telegram: start, chat_id=%s, model=%s, text_length=%s",
        chat_id,
        model,
        len(summary_html_text) if summary_html_text else 0,
    )
    for attempt in range(1, TELEGRAM_SEND_MAX_ATTEMPTS + 1):
        if not summary_html_text:
            logger.error("send_to_telegram: attempt %s/%s, text is empty or None", attempt, TELEGRAM_SEND_MAX_ATTEMPTS)
        elif len(summary_html_text) > TELEGRAM_MAX_MESSAGE_LENGTH:
            logger.warning(
                "send_to_telegram: attempt %s/%s, text length %s exceeds Telegram limit %s",
                attempt,
                TELEGRAM_SEND_MAX_ATTEMPTS,
                len(summary_html_text),
                TELEGRAM_MAX_MESSAGE_LENGTH,
            )
        try:
            time.sleep(5)
            telegram_message_response = requests.post(
                f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
                data={"chat_id": chat_id, "text": summary_html_text, "parse_mode": "HTML"},
                timeout=20,
            )
            logger.info(
                "send_to_telegram: attempt %s/%s, HTTP status=%s",
                attempt,
                TELEGRAM_SEND_MAX_ATTEMPTS,
                telegram_message_response.status_code,
            )
            response_dict = telegram_message_response.json()
            if not response_dict:
                logger.warning(
                    "send_to_telegram: attempt %s/%s, empty response body: %r",
                    attempt,
                    TELEGRAM_SEND_MAX_ATTEMPTS,
                    telegram_message_response.text,
                )
                continue
            if response_dict.get("ok"):
                message_id = (response_dict.get("result") or {}).get("message_id")
                logger.info(
                    "send_to_telegram: success on attempt %s/%s, message_id=%s",
                    attempt,
                    TELEGRAM_SEND_MAX_ATTEMPTS,
                    message_id,
                )
                return True
            logger.warning(
                "send_to_telegram: attempt %s/%s, Telegram rejected message: error_code=%s, description=%s",
                attempt,
                TELEGRAM_SEND_MAX_ATTEMPTS,
                response_dict.get("error_code"),
                response_dict.get("description"),
            )
            logger.debug("send_to_telegram: rejected text: %s", summary_html_text)
            if attempt < TELEGRAM_SEND_MAX_ATTEMPTS:
                logger.info("send_to_telegram: asking %s to fix HTML format", settings.default_gemini_fast_model)
                summary_html_text = _fix_format_or_keep(summary_html_text)
                logger.info(
                    "send_to_telegram: fixed text length=%s",
                    len(summary_html_text) if summary_html_text else 0,
                )
        except Exception:
            logger.exception("send_to_telegram: attempt %s/%s raised an exception", attempt, TELEGRAM_SEND_MAX_ATTEMPTS)
    logger.error("send_to_telegram: failed after %s attempts, message NOT sent", TELEGRAM_SEND_MAX_ATTEMPTS)
    return False


def generate_llm_response_and_send_to_telegram(
    prompt: str, items: list[dict], method: str = "gemini", model: str = None, num_calls: int = 1
) -> None:
    summary_html_text_list = generate_llm_response(prompt, items, method, model, num_calls)
    for summary_html_text in summary_html_text_list:
        send_to_telegram(summary_html_text, model=model)


def test_get_daily_report_multimodal(
    method: str = "gemini", timestamp: int = None, test_mode: bool = False, model: str = None, num_calls: int = 1
):
    items = get_daily_group_chat(timestamp)
    prompt = get_prompt(timestamp)
    if test_mode:
        for test_model in test_list:
            generate_llm_response_and_send_to_telegram(prompt, items, method, test_model, num_calls)
    else:
        generate_llm_response_and_send_to_telegram(prompt, items, method, model, num_calls=num_calls)
