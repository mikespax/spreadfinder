# services/earnings_utils.py
from datetime import datetime, timedelta
import logging

def format_earnings_info(next_earnings_date, earnings_time, days_to_er):
    logging.info(f"Formatting earnings info - Input: date={next_earnings_date}, time={earnings_time}, days_to_er={days_to_er}")

    if not next_earnings_date:
        logging.warning("No earnings date provided")
        return None  # Return None if no earnings date is available

    try:
        # Check if next_earnings_date is already a datetime object
        if isinstance(next_earnings_date, datetime):
            date_obj = next_earnings_date
            logging.info(f"next_earnings_date is already a datetime object: {date_obj}")
        else:
            # If it's a string, parse it
            date_obj = datetime.strptime(next_earnings_date, "%Y-%m-%d")
            logging.info(f"Parsed next_earnings_date string to datetime: {date_obj}")
        
        # Format the date without abbreviations
        formatted_date = date_obj.strftime("%B %d, %Y")
        logging.info(f"Formatted date: {formatted_date}")
        
        earnings_time_str = ""
        earnings_datetime = None
        if earnings_time:
            if earnings_time.lower() == "before open":
                earnings_time_str = "before market open"
                earnings_datetime = date_obj.replace(hour=9, minute=30)  # Assuming market opens at 9:30 AM
            elif earnings_time.lower() == "after close":
                earnings_time_str = "after market close"
                earnings_datetime = date_obj.replace(hour=16, minute=0)  # Assuming market closes at 4:00 PM
            else:
                earnings_time_str = earnings_time
            logging.info(f"Earnings time string: {earnings_time_str}")
            logging.info(f"Earnings datetime: {earnings_datetime}")

        # Calculate hours until earnings
        now = datetime.now()
        hours_str = ""
        if earnings_datetime:
            time_until_earnings = earnings_datetime - now
            hours_until_earnings = max(0, time_until_earnings.total_seconds() / 3600)
            if hours_until_earnings < 200:
                hours_str = f"in {int(hours_until_earnings)} hours"
            logging.info(f"Hours until earnings: {hours_str}")

        parts = [
            f"The next Earnings Report is scheduled for {formatted_date}",
            earnings_time_str,
            hours_str
        ]

        # Filter out empty parts and join with commas
        result = ", ".join(filter(bool, parts)) + "."
        logging.info(f"Final formatted earnings info: {result}")
        return result

    except (ValueError, TypeError) as e:
        logging.error(f"Error formatting earnings info: {str(e)}")
        return None  # Return None if date parsing fails or for any other error