"""Настройки для локальной разработки."""
import os

from .base import *  # noqa: F403

DEBUG = True
# В разработке по умолчанию — синтетические фикстуры (без интернета); переопределяется SOURCE_MODE_<ИСТОЧНИК>.
SOURCE_MODES = {name: os.environ.get(f"SOURCE_MODE_{name}", "mock") for name in SOURCE_MODES}  # noqa: F405
