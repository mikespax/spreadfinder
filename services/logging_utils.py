# services/logging_utils.py

import contextlib
import logging

@contextlib.contextmanager
def suppress_logging():
    logging.disable(logging.CRITICAL)
    try:
        yield
    finally:
        logging.disable(logging.NOTSET)
