"""Application entry point: the kernel plus the built-in module set."""

import logging

from app.config import get_settings
from app.kernel import Kernel
from app.modules import builtin_modules

logging.basicConfig(level=logging.INFO)

app = Kernel(get_settings(), builtin_modules()).create_app()
