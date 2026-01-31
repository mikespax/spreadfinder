from datetime import datetime, time, timedelta
import pytz
from utils.cache import local_cache
import logging

def is_market_open():
    eastern = pytz.timezone('US/Eastern')
    now = datetime.now(eastern)
    
    # Check if it's a weekday
    if now.weekday() < 5:
        market_open = time(9, 30)
        market_close = time(16, 0)
        return market_open <= now.time() < market_close
    return False

def get_market_status_and_time():
    eastern = pytz.timezone('US/Eastern')
    now = datetime.now(eastern)
    
    market_open = time(9, 30)
    market_close = time(16, 0)
    
    if is_market_open():
        time_diff = datetime.combine(now.date(), market_close).replace(tzinfo=eastern) - now
        status = "Open"
        status_text = "until close"
    else:
        if now.weekday() < 5:  # Weekday
            if now.time() < market_open:
                time_diff = datetime.combine(now.date(), market_open).replace(tzinfo=eastern) - now
            else:  # After market close
                next_day = now.date() + timedelta(days=1)
                if next_day.weekday() > 4:  # If next day is weekend
                    days_ahead = 7 - now.weekday()
                    next_day = now.date() + timedelta(days=days_ahead)
                next_open = datetime.combine(next_day, market_open).replace(tzinfo=eastern)
                time_diff = next_open - now
        else:  # Weekend
            days_ahead = 7 - now.weekday()
            if days_ahead == 1:  # It's Saturday
                days_ahead = 2
            elif days_ahead == 7:  # It's Sunday
                days_ahead = 1
            next_open = datetime.combine(now.date() + timedelta(days=days_ahead), market_open).replace(tzinfo=eastern)
            time_diff = next_open - now
        status = "Closed"
        status_text = "until open"
    
    time_diff_str = str(time_diff).split('.')[0]  # Remove microseconds
    return status, time_diff_str, status_text


def update_api_usage(headers):
    if headers:
        tokens_remaining = headers.get('x-api-ratelimit-remaining', 'N/A')
        reset_time = headers.get('x-api-ratelimit-reset', 'N/A')
        total_tokens = headers.get('x-api-ratelimit-limit', 'N/A')
        usage_data = {
            'tokens_remaining': tokens_remaining, 
            'reset_time': reset_time,
            'total_tokens': total_tokens
        }
        local_cache.set('api_usage', usage_data)
        logging.debug(f"Updated api_usage in cache: {usage_data}")
    else:
        logging.warning("No headers provided to update_api_usage")


def get_api_usage():
    usage = local_cache.get('api_usage')
    #logging.debug(f"Retrieved api_usage from cache: {usage}")
    
    if usage:
        tokens_remaining = usage.get('tokens_remaining', 'N/A')
        reset_time = usage.get('reset_time', 'N/A')
        total_tokens = usage.get('total_tokens', 'N/A')

        #logging.debug(f"Tokens remaining: {tokens_remaining}, Reset time: {reset_time}, Total tokens: {total_tokens}")

        if reset_time != 'N/A':
            try:
                reset_datetime = datetime.fromtimestamp(int(reset_time), tz=pytz.utc)
                time_until_reset = reset_datetime - datetime.now(pytz.utc)
                hours, remainder = divmod(time_until_reset.seconds, 3600)
                minutes, seconds = divmod(remainder, 60)
                reset_time_str = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
            except ValueError as e:
                logging.error(f"Error processing reset time: {e}")
                reset_time_str = 'N/A'
        else:
            reset_time_str = 'N/A'

        #logging.debug(f"Returning: {tokens_remaining}, {reset_time_str}, {total_tokens}")
        return tokens_remaining, reset_time_str, total_tokens
    
    logging.debug("No usage data in cache, returning default values")
    return 'N/A', 'N/A', 'N/A'

