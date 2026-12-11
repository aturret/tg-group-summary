import logging
import os

from tg_summary_core.config import settings
from tg_summary_core.report.report_generate import test_get_daily_report_multimodal

if __name__ == "__main__":
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    test_get_daily_report_multimodal("gemini", model=settings.summary_model, num_calls=1, timestamp=1796673600)
