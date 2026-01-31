import functools
import logging
from flask import current_app

def debug_output(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        print(f"Entering {f.__name__}")  # Add this line
        try:
            current_app.logger.debug(f"Entering {f.__name__}")
            result = f(*args, **kwargs)
            current_app.logger.debug(f"Exiting {f.__name__}")
            print(f"Exiting {f.__name__}")  # And this line
            return result
        except Exception as e:
            current_app.logger.error(f"Exception in {f.__name__}: {str(e)}")
            print(f"Exception in {f.__name__}: {str(e)}")  # And this line
            raise
    return wrapper
