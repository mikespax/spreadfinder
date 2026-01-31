import sys
import os
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import argparse
import requests
import sqlite3
from datetime import datetime, timedelta
import time
import random
from config import Config
from services.proxy_service import make_request_with_proxy, proxy
import logging
from requests.exceptions import RequestException
from tenacity import retry, stop_after_attempt, wait_exponential
from requests.exceptions import RequestException, Timeout
import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

DB_NAME = Config.EARNINGS_DB_PATH
MAX_RETRIES = 5
BASE_DELAY = 1
MAX_DELAY = 60

class TooManyRequestsException(Exception):
    pass

@retry(
    stop=stop_after_attempt(MAX_RETRIES),
    wait=wait_exponential(multiplier=1, min=BASE_DELAY, max=MAX_DELAY),
    retry=lambda e: isinstance(e, (RequestException, TooManyRequestsException))
)
def fetch_er_data_with_retry(date):
    url = f"https://api.nasdaq.com/api/calendar/earnings?date={date.strftime('%Y-%m-%d')}"
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'en-US,en;q=0.9',
        'Referer': 'https://www.nasdaq.com/',
        'Origin': 'https://www.nasdaq.com',
    }
    try:
        response = make_request_with_proxy(
            url,
            headers=headers,
            timeout=60,  # Increased timeout
            verify=False  # Disable SSL verification (use with caution)
        )
        if response.status_code == 200:
            return response.json()
        elif response.status_code == 429:
            raise TooManyRequestsException("Rate limit exceeded")
        else:
            response.raise_for_status()
    except Timeout:
        logger.warning(f"Request timed out for {date}")
        raise
    except RequestException as e:
        logger.warning(f"Request failed for {date}: {str(e)}")
        raise
    except Exception as e:
        logger.error(f"Unexpected error for {date}: {str(e)}")
        raise


def is_market_day(date):
    return date.weekday() < 5  # Monday = 0, Friday = 4

def generate_market_dates(start_date, end_date):
    dates = []
    current_date = start_date
    while current_date <= end_date:
        if is_market_day(current_date):
            dates.append(current_date)
        current_date += timedelta(days=1)
    return dates
    

def create_er_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS historical_er
                 (date TEXT, 
                  time TEXT,
                  ticker TEXT, 
                  company_name TEXT, 
                  eps REAL, 
                  eps_forecast REAL, 
                  surprise REAL, 
                  market_cap TEXT, 
                  fiscal_quarter_ending TEXT,
                  number_of_estimates INTEGER,
                  PRIMARY KEY (date, ticker))''')
    conn.commit()
    conn.close()


def store_er_data(data, date):
    if not data or 'data' not in data or 'rows' not in data['data'] or data['data']['rows'] is None:
        logger.warning(f"No earnings data for {date}")
        return

    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    def parse_float(value):
        if value == '' or value == 'N/A':
            return None
        value = value.replace('$', '').replace(',', '')
        if value.startswith('(') and value.endswith(')'):
            return -float(value[1:-1])
        try:
            return float(value)
        except ValueError:
            logger.warning(f"Could not convert {value} to float for {row.get('symbol', 'Unknown')} on {date}")
            return None

    for row in data['data']['rows']:
        eps = parse_float(row.get('eps', 'N/A'))
        eps_forecast = parse_float(row.get('epsForecast', 'N/A'))
        surprise = parse_float(row.get('surprise', 'N/A'))
        market_cap = row.get('marketCap', 'N/A')  # Keep as string
        
        try:
            number_of_estimates = int(row.get('noOfEsts', 0))
        except ValueError:
            number_of_estimates = 0
            logger.warning(f"Could not convert noOfEsts to int for {row.get('symbol', 'Unknown')} on {date}")

        c.execute('''INSERT OR REPLACE INTO historical_er 
                     (date, time, ticker, company_name, eps, eps_forecast, surprise, market_cap, fiscal_quarter_ending, number_of_estimates)
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                  (date.strftime('%Y-%m-%d'),
                   row.get('time', 'time-not-supplied'),
                   row.get('symbol', ''),
                   row.get('name', ''),
                   eps,
                   eps_forecast,
                   surprise,
                   market_cap,
                   row.get('fiscalQuarterEnding', ''),
                   number_of_estimates))
    
    conn.commit()
    conn.close()


def get_collected_dates():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('SELECT DISTINCT date FROM historical_er')
    collected_dates = set(row[0] for row in c.fetchall())
    conn.close()
    return collected_dates

def get_last_collected_date():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('SELECT MAX(date) FROM historical_er')
    last_date = c.fetchone()[0]
    conn.close()
    return datetime.strptime(last_date, '%Y-%m-%d') if last_date else None

def collect_historical_er_data(years=10):
    create_er_table()
    end_date = datetime.now()
    start_date = end_date - timedelta(days=years*365)
    
    logger.info(f"Collecting data from {start_date} to {end_date}")
    
    market_dates = generate_market_dates(start_date, end_date)
    collected_dates = get_collected_dates()
    
    total_dates = len(market_dates)
    new_dates = [date for date in market_dates if date.strftime('%Y-%m-%d') not in collected_dates]
    
    logger.info(f"Total market dates: {total_dates}")
    logger.info(f"New dates to collect: {len(new_dates)}")
    
    for i, date in enumerate(new_dates, 1):
        try:
            logger.info(f"Fetching ER data for {date} (Progress: {i}/{len(new_dates)})")
            data = fetch_er_data_with_retry(date)
            if data:
                logger.info(f"Successfully fetched data for {date}. Processing...")
                store_er_data(data, date)
                logger.info(f"Data for {date} successfully stored.")
            else:
                logger.warning(f"No data returned for {date}")
            time.sleep(random.uniform(1, 3))  # Random delay to avoid rate limiting
        except Exception as e:
            logger.error(f"Failed to fetch or store data for {date}: {str(e)}", exc_info=True)
            if 'data' in locals():
                logger.error(f"Problematic data: {data}")

def update_er_data():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('SELECT MAX(date) FROM historical_er')
    last_date = c.fetchone()[0]
    conn.close()
    
    if last_date:
        start_date = datetime.strptime(last_date, '%Y-%m-%d') + timedelta(days=1)
    else:
        start_date = datetime.now() - timedelta(days=5*365)
    
    end_date = datetime.now()
    market_dates = generate_market_dates(start_date, end_date)
    
    for date in market_dates:
        try:
            logger.info(f"Updating ER data for {date}")
            data = fetch_er_data_with_retry(date)
            if data:
                store_er_data(data, date)
            time.sleep(random.uniform(1, 3))  # Random delay to avoid rate limiting
        except Exception as e:
            logger.error(f"Failed to update data for {date}: {str(e)}")

def sync_with_existing_er_data():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    # Fetch all data from historical_er
    c.execute('''SELECT ticker, date, eps, eps_forecast, surprise
                 FROM historical_er
                 ORDER BY ticker, date''')
    historical_data = c.fetchall()
    
    # Insert all historical data into the earnings table
    for ticker, date, eps, eps_forecast, surprise in historical_data:
        c.execute('''INSERT OR REPLACE INTO earnings
                     (ticker, earnings_date, eps, eps_forecast, surprise, is_historical, last_updated)
                     VALUES (?, ?, ?, ?, ?, 1, ?)''',
                  (ticker, date, eps, eps_forecast, surprise, datetime.now().isoformat()))
    
    conn.commit()
    conn.close()



def check_earnings_table_structure():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("PRAGMA table_info(earnings)")
    columns = [column[1] for column in c.fetchall()]
    conn.close()
    print("Columns in earnings table:", columns)
    return columns


if __name__ == "__main__":
    # Check if the script is being run from the correct directory
    if not os.path.exists(Config.EARNINGS_DB_PATH):
        print("Error: This script must be run from the root directory of the project.")
        print("Please run it using: python -m services.er_data_collector")
        sys.exit(1)

    parser = argparse.ArgumentParser(description="Collect historical earnings report data.")
    parser.add_argument('--full', action='store_true', help="Perform a full recollection of data")
    parser.add_argument('--years', type=int, default=10, help="Number of years to collect data for")
    args = parser.parse_args()

    if args.full:
        # Delete all existing data
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        c.execute('DELETE FROM historical_er')
        conn.commit()
        conn.close()
        logger.info(f"Existing data cleared. Performing full recollection for {args.years} years.")

    collect_historical_er_data(args.years)
    sync_with_existing_er_data()
    print("Historical ER data collection and sync completed.")
