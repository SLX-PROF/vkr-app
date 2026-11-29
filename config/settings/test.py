"""Настройки для автотестов: все источники — синтетические фикстуры, без обращений в интернет."""
from .base import *  # noqa: F403

DEBUG = True
SOURCE_MODES = {name: "mock" for name in SOURCE_MODES}  # noqa: F405
