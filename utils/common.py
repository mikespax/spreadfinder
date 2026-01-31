from flask import g, current_app
from utils.market_utils import get_market_status_and_time, get_api_usage
from datetime import datetime, timedelta
import pytz
import os

FETCH_IN_PROGRESS_FLAG = 'fetch_in_progress.flag'

def set_fetch_flag():
    with open(FETCH_IN_PROGRESS_FLAG, 'w') as f:
        f.write('1')

def clear_fetch_flag():
    if os.path.exists(FETCH_IN_PROGRESS_FLAG):
        os.remove(FETCH_IN_PROGRESS_FLAG)

def is_fetch_in_progress():
    return os.path.exists(FETCH_IN_PROGRESS_FLAG)

def update_common_data():
    #current_app.logger.debug("Updating common data...")
    last_known_tokens = 0  # Initialize here to ensure it's always defined
    try:
        market_status, time_diff, status_text = get_market_status_and_time()
        #current_app.logger.debug(f"Market status: {market_status}, Time diff: {time_diff}, Status text: {status_text}")
        
        api_usage = get_api_usage()
        #current_app.logger.debug(f"API usage returned: {api_usage}")
        
        if len(api_usage) != 3:
            current_app.logger.error(f"Unexpected number of values returned from get_api_usage(): {len(api_usage)}")
            tokens_remaining, reset_time, total_tokens = 'N/A', 'N/A', 'N/A'
        else:
            tokens_remaining, reset_time, total_tokens = api_usage

        # Load last known token count
        if os.path.exists('last_known_tokens.txt'):
            with open('last_known_tokens.txt', 'r') as f:
                last_known_tokens = int(f.read().strip())

        # Update last known token count if we have a valid new value
        if tokens_remaining != 'N/A':
            tokens_remaining = int(tokens_remaining)
            with open('last_known_tokens.txt', 'w') as f:
                f.write(str(tokens_remaining))
        else:
            tokens_remaining = last_known_tokens

        est_tz = pytz.timezone('US/Eastern')
        now = datetime.now(est_tz)
        market_reset_time = now.replace(hour=9, minute=30, second=0, microsecond=0)
        if now > market_reset_time:
            market_reset_time += timedelta(days=1)
        time_until_reset = market_reset_time - now
        hours, remainder = divmod(time_until_reset.seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        reset_time_str = f"{hours:02d}:{minutes:02d}:{seconds:02d}"

        g.common_data = {
            'market_status': market_status,
            'time_diff': time_diff,
            'status_text': status_text,
            'tokens_remaining': tokens_remaining,
            'formatted_tokens_remaining': f"{tokens_remaining:,}",
            'reset_time': reset_time,  # This is the API reset time
            'market_reset_time': reset_time_str,  # This is the market reset time
            'total_tokens': total_tokens
        }
        #current_app.logger.debug(f"g.common_data set to: {g.common_data}")
    except Exception as e:
        current_app.logger.error(f"Error updating common data: {e}")
        g.common_data = {
            'market_status': 'Unknown',
            'time_diff': 'N/A',
            'status_text': 'Error',
            'tokens_remaining': last_known_tokens,
            'formatted_tokens_remaining': 'N/A',
            'reset_time': 'N/A',
            'market_reset_time': 'N/A',
            'total_tokens': 'N/A'
        }
    return g.common_data
