import os
import sqlite3
import requests
from datetime import datetime, timedelta, timezone, time
import json
from config import Config
import logging
logging.basicConfig(level=logging.INFO)
import fcntl
import pytz
from utils.cache import local_cache
import re
import time as time_module
import random
from contextlib import contextmanager
from flask import current_app
import yfinance as yf
from utils.debug import debug_output
from services.market_data import fetch_next_earnings
from services.er_data_collector import collect_historical_er_data, sync_with_existing_er_data, get_last_collected_date
logger = logging.getLogger(__name__)

DB_NAME = Config.EARNINGS_DB_PATH
UPDATE_LOCK_KEY = 'earnings_update_in_progress'

@contextmanager
def get_db_connection():
    conn = None
    try:
        conn = sqlite3.connect(DB_NAME, timeout=20)
        conn.row_factory = sqlite3.Row
        yield conn
    finally:
        if conn:
            conn.close()

@contextmanager
def file_lock(lock_file):
    try:
        with open(lock_file, 'w') as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
    except IOError:
        logging.info("Earnings database update already in progress. Skipping.")
        raise
    finally:
        fcntl.flock(f, fcntl.LOCK_UN)
        os.remove(lock_file)

def create_earnings_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute('''CREATE TABLE IF NOT EXISTS earnings
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  ticker TEXT,
                  earnings_date DATE,
                  report_time TEXT,
                  last_updated TEXT)''')
    
    conn.commit()
    conn.close()
    logger.info("Earnings table created or updated.")


def fetch_historical_earnings_data(ticker):
    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            end_date = datetime.now(timezone.utc)
            start_date = end_date - timedelta(days=5*365)

            query = '''
            SELECT earnings_date, report_time, eps, eps_forecast, surprise
            FROM earnings
            WHERE ticker = ? AND earnings_date BETWEEN ? AND ? AND is_historical = 1
            ORDER BY earnings_date DESC
            '''

            cursor.execute(query, (ticker, start_date.strftime('%Y-%m-%d'), end_date.strftime('%Y-%m-%d')))
            results = cursor.fetchall()

            if not results:
                logging.warning(f"No historical earnings data found for {ticker}")
                return []

            historical_data = [
                (row['earnings_date'], 
                 row['report_time'] or 'time-not-supplied', 
                 row['eps'], 
                 row['eps_forecast'], 
                 row['surprise']) for row in results
            ]

            logging.info(f"Retrieved {len(historical_data)} historical earnings records for {ticker}")
            return historical_data

    except sqlite3.Error as e:
        logging.error(f"Database error when fetching historical earnings data for {ticker}: {str(e)}")
        return []
    except Exception as e:
        logging.error(f"Unexpected error fetching historical earnings data for {ticker}: {str(e)}")
        return []

def fetch_future_earnings_data(ticker):
    try:
        with get_db_connection() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT earnings_date, report_time
                FROM earnings
                WHERE ticker = ? AND earnings_date >= DATE('now')
                ORDER BY earnings_date
                LIMIT 1
            ''', (ticker,))
            result = cursor.fetchone()

            if result:
                return result['earnings_date'], result['report_time']
            else:
                return None
    except sqlite3.Error as e:
        logging.error(f"Error fetching future earnings data for {ticker} from database: {e}")
        return None
    except Exception as e:
        logging.error(f"Unexpected error fetching future earnings data for {ticker}: {e}")
        return None


def perform_maintenance():
    update_historical_flags()
    inconsistent_count = verify_data_consistency()
    if inconsistent_count > 0:
        logging.warning("Data inconsistencies found. Running cleanup...")
        cleanup_earnings_data()
    cleanup_old_future_dates()
    logging.info("Database maintenance completed")


def get_all_tickers():
    all_tickers = set()
    categories_path = os.path.join(Config.BASE_DIR, 'static', 'categories.js')
    
    with open(categories_path, 'r') as f:
        content = f.read()
        match = re.search(r'window\.tickerCategories\s*=\s*({.*?});', content, re.DOTALL | re.MULTILINE)
        if match:
            categories_str = match.group(1)
            categories_str = re.sub(r'(\w+):', r'"\1":', categories_str)
            categories_str = categories_str.replace("'", '"')
            try:
                categories = json.loads(categories_str)
                for category, tickers in categories.items():
                    all_tickers.update(tickers)
            except json.JSONDecodeError as e:
                logging.error(f"Failed to parse categories JSON: {e}")
        else:
            logging.error("Failed to extract categories from categories.js")
    
    return list(all_tickers)

def get_relevant_tickers():
    all_tickers = set()
    categories_path = os.path.join(Config.BASE_DIR, 'static', 'categories.js')
    
    with open(categories_path, 'r') as f:
        content = f.read()
        match = re.search(r'window\.tickerCategories\s*=\s*({.*?});', content, re.DOTALL | re.MULTILINE)
        if match:
            categories_str = match.group(1)
            categories_str = re.sub(r'(\w+):', r'"\1":', categories_str)
            categories_str = categories_str.replace("'", '"')
            try:
                categories = json.loads(categories_str)
                all_tickers.update(categories.get('ALL', []))
            except json.JSONDecodeError as e:
                logging.error(f"Failed to parse categories JSON: {e}")
        else:
            logging.error("Failed to extract categories from categories.js")
    
    return list(all_tickers)

def remove_irrelevant_tickers():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    # Get all tickers we want to keep
    relevant_tickers = set(get_all_tickers())
    
    try:
        # Get all tickers currently in the database
        c.execute("SELECT DISTINCT ticker FROM earnings")
        db_tickers = set([row[0] for row in c.fetchall()])
        
        # Find tickers to remove
        tickers_to_remove = db_tickers - relevant_tickers
        
        # Remove irrelevant tickers
        for ticker in tickers_to_remove:
            c.execute("DELETE FROM earnings WHERE ticker = ?", (ticker,))
        
        removed_count = len(tickers_to_remove)
        conn.commit()
        
        logging.info(f"Removed {removed_count} irrelevant tickers from the database")
        print(f"Removed {removed_count} irrelevant tickers from the database")
        
    except Exception as e:
        logging.error(f"Error removing irrelevant tickers: {str(e)}")
        conn.rollback()
    finally:
        conn.close()



def merge_er_data():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    # Merge historical data
    c.execute('''INSERT OR REPLACE INTO unified_earnings_reports
                 (ticker, earnings_date, report_time, eps, eps_forecast, surprise, is_historical, last_updated)
                 SELECT ticker, date, report_time, eps, eps_forecast, surprise, 1, datetime('now')
                 FROM historical_er''')
    
    # Merge future data
    c.execute('''INSERT OR REPLACE INTO unified_earnings_reports
                 (ticker, earnings_date, report_time, is_historical, last_updated)
                 SELECT ticker, earnings_date, report_time, 0, last_updated
                 FROM earnings
                 WHERE earnings_date IS NOT NULL''')
    
    conn.commit()
    conn.close()
    logger.info("Earnings data merged into unified table.")

def get_historical_er_dates(ticker, start_date, end_date):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute('''SELECT earnings_date, report_time, eps, eps_forecast, surprise
                 FROM earnings
                 WHERE ticker = ? AND earnings_date BETWEEN ? AND ?
                 ORDER BY earnings_date''', (ticker, start_date, end_date))
    
    results = c.fetchall()
    conn.close()
    
    return results

def update_future_earnings(ticker=None):
    logging.info(f"Starting update_future_earnings for {'all tickers' if ticker is None else ticker}")
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    try:
        # Check and ensure all required columns exist
        c.execute("PRAGMA table_info(earnings)")
        columns = [col[1] for col in c.fetchall()]
        required_columns = ['invalid_check_count', 'is_historical']
        
        for column in required_columns:
            if column not in columns:
                c.execute(f"ALTER TABLE earnings ADD COLUMN {column} INTEGER DEFAULT 0")
                conn.commit()
                logging.info(f"Added '{column}' column to earnings table")

        today = datetime.now(timezone.utc).date()
        update_threshold = today - timedelta(days=30)
        upcoming_threshold = today + timedelta(days=60)
        
        if ticker:
            tickers = [ticker]
        else:
            c.execute("""
                SELECT DISTINCT ticker FROM earnings
                WHERE DATE(earnings_date) = ?
                OR DATE(last_updated) <= ?
                OR (DATE(earnings_date) BETWEEN ? AND ? AND is_historical = 0)
            """, (today, update_threshold, today, upcoming_threshold))
            tickers = [row[0] for row in c.fetchall()]

        logging.info(f"Checking {len(tickers)} tickers for updates")

        updated_count = 0
        removed_count = 0
        
        for current_ticker in tickers:
            logging.info(f"Fetching next earnings for {current_ticker}")
            try:
                next_er_date, next_er_time, status_code = fetch_earnings_data(current_ticker)
                
                if next_er_date:
                    c.execute('''
                        INSERT OR REPLACE INTO earnings
                        (ticker, earnings_date, report_time, last_updated, invalid_check_count)
                        VALUES (?, ?, ?, ?, 0)
                    ''', (current_ticker, next_er_date, next_er_time, datetime.now(timezone.utc).isoformat()))
                    
                    updated_count += 1
                    logging.info(f"Updated future earnings date for {current_ticker}: {next_er_date} {next_er_time}")
                else:
                    c.execute("""
                        SELECT COUNT(*), MAX(last_updated), invalid_check_count 
                        FROM earnings 
                        WHERE ticker = ?
                    """, (current_ticker,))
                    
                    result = c.fetchone()
                    historical_count, last_updated, invalid_check_count = (result or (0, None, 0))

                    days_since_update = (datetime.now(timezone.utc) - datetime.fromisoformat(last_updated)).days if last_updated else float('inf')

                    if status_code == 404:
                        invalid_check_count += 1
                    
                    if historical_count == 0 or days_since_update > 365 or invalid_check_count >= 3:
                        c.execute("DELETE FROM earnings WHERE ticker = ?", (current_ticker,))
                        removed_count += 1
                        logging.info(f"Removed ticker {current_ticker} due to reasons: {'lack of data' if historical_count == 0 else 'staleness' if days_since_update > 365 else 'repeated invalid checks'}")
                    else:
                        c.execute("""
                            UPDATE earnings 
                            SET invalid_check_count = ?, last_updated = ? 
                            WHERE ticker = ?
                        """, (invalid_check_count, datetime.now(timezone.utc).isoformat(), current_ticker))
                        logging.warning(f"No future earnings date found for {current_ticker}, but historical data exists. Invalid check count: {invalid_check_count}")

            except Exception as e:
                logging.error(f"Error updating {current_ticker}: {str(e)}", exc_info=True)

        conn.commit()

    except Exception as e:
        logging.error(f"Database error in update_future_earnings: {str(e)}")
        conn.rollback()
    finally:
        conn.close()
        
    logging.info(f"Updated future earnings dates for {updated_count} tickers")
    logging.info(f"Removed {removed_count} tickers due to lack of data, staleness, or repeated invalid checks")
    print(f"Updated future earnings dates for {updated_count} tickers")
    print(f"Removed {removed_count} tickers due to lack of data, staleness, or repeated invalid checks")

def fetch_earnings_data(ticker):
    url = f"https://api.marketdata.app/v1/stocks/earnings/{ticker}/"
    params = {
        'token': Config.API_KEY,
        'human': 'true'
    }
    logging.info(f"Fetching earnings data for {ticker}")
    
    try:
        response = None
        
        for cache_attempt in [True, False]:
            cache_param = {'feed': 'cached'} if cache_attempt else {}
            response = requests.get(url, params={**params, **cache_param}, timeout=10)
            logging.info(f"API response status (cache={cache_attempt}): {response.status_code}")
            
            if response.status_code in [200, 203]:
                break

        if response is None or response.status_code not in [200, 203]:
            logging.error(f"Failed to retrieve earnings data for {ticker}: {response.status_code if response else 'No response'}")
            return None, None, response.status_code if response else 500
        
        data = response.json()
        #logging.info(f"Raw API response: {json.dumps(data, indent=2)}")
        
        if 'reportDate' not in data:
            if 'Report Date' in data:  # Check for the new key name
                data['reportDate'] = data['Report Date']
            else:
                logging.error(f"'reportDate' or 'Report Date' not found in API response for {ticker}")
                return None, None, response.status_code
        
        if not isinstance(data['reportDate'], list):
            logging.error(f"'reportDate' is not a list for {ticker}: {type(data['reportDate'])}")
            return None, None, response.status_code
        
        if len(data['reportDate']) == 0:
            logging.warning(f"No earnings dates found for {ticker}")
            return None, None, response.status_code
        
        now = datetime.now(timezone.utc)
        logging.info(f"Current time: {now}")
        
        future_earnings = []
        for i, timestamp in enumerate(data['reportDate']):
            er_date = datetime.fromtimestamp(timestamp, timezone.utc)
            report_time = data.get('reportTime', data.get('Report Time', []))[i]
            logging.info(f"Earnings date {i+1}: {er_date} ({report_time})")
            if er_date > now:
                future_earnings.append((er_date, report_time))
        
        if future_earnings:
            next_er_date, next_er_time = min(future_earnings, key=lambda x: x[0])
            logging.info(f"Next earnings date for {ticker}: {next_er_date} ({next_er_time})")
            return next_er_date.strftime('%Y-%m-%d'), next_er_time, response.status_code
        else:
            logging.warning(f"No future earnings dates found for {ticker}")
            return None, None, response.status_code
        
    except Exception as e:
        logging.error(f"Error fetching earnings for {ticker}: {e}", exc_info=True)
        return None, None, 500

def update_earnings_database():
    logging.info("Starting earnings database update...")
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    try:
        tickers = get_all_tickers()
        for ticker in tickers:
            earnings_data = fetch_earnings_data(ticker)
            if earnings_data:
                earnings_date, report_time, _ = earnings_data
                update_ticker_earnings(c, ticker, earnings_date, report_time)
            else:
                logging.warning(f"No earnings data found for {ticker}")
        
        conn.commit()
        logging.info("Earnings database update completed successfully")
    except Exception as e:
        logging.error(f"Error updating earnings database: {str(e)}")
        conn.rollback()
    finally:
        conn.close()
    
    local_cache.set('earnings_db_last_updated', datetime.now(pytz.UTC).isoformat())

def update_ticker_earnings(cursor, ticker, earnings_date, report_time):
    try:
        cursor.execute('''
            INSERT OR REPLACE INTO earnings
            (ticker, earnings_date, report_time, is_historical, last_updated)
            VALUES (?, ?, ?, 0, ?)
        ''', (ticker, earnings_date, report_time, datetime.now(timezone.utc).isoformat()))
        logging.info(f"Updated earnings for {ticker}: {earnings_date} ({report_time})")
    except Exception as e:
        logging.error(f"Error updating earnings for {ticker}: {e}")
        raise

def fetch_sample_earnings_data():
    # Add this function to earnings_data.py
    sample_tickers = ['AAPL', 'GOOGL', 'MSFT', 'AMZN', 'FB']
    earnings_data = []
    for ticker in sample_tickers:
        data = fetch_earnings_data(ticker)
        if data[0]:  # If earnings_date is not None
            earnings_data.append({
                'ticker': ticker,
                'earnings_date': data[0],
                'report_time': data[1]
            })
    return earnings_data

def update_ticker_earnings(cursor, ticker):
    logging.info(f"Updating earnings for {ticker}")
    try:
        # Fetch historical data
        historical_data = fetch_historical_earnings_data(ticker)
        for date, time, eps, eps_forecast, surprise in historical_data:
            cursor.execute('''
                INSERT OR REPLACE INTO earnings
                (ticker, earnings_date, report_time, eps, eps_forecast, surprise, is_historical, last_updated)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            ''', (ticker, date, time, eps, eps_forecast, surprise, datetime.now(timezone.utc).isoformat()))

        # Fetch future earnings date
        future_data = fetch_future_earnings_data(ticker)
        if future_data:
            date, time = future_data
            cursor.execute('''
                INSERT OR REPLACE INTO earnings
                (ticker, earnings_date, report_time, is_historical, last_updated)
                VALUES (?, ?, ?, 0, ?)
            ''', (ticker, date, time, datetime.now(timezone.utc).isoformat()))

        logging.info(f"Successfully updated earnings for {ticker}")
    except Exception as e:
        logging.error(f"Error updating earnings for {ticker}: {e}")
        raise


def update_ticker_earnings(cursor, ticker, earnings_date, report_time):
    now = datetime.now(timezone.utc).isoformat()
    cursor.execute('''INSERT OR REPLACE INTO earnings 
                      (ticker, earnings_date, report_time, is_historical, last_updated) 
                      VALUES (?, ?, ?, 0, ?)''', 
                   (ticker, earnings_date, report_time, now))
    logging.info(f"Updated earnings data for {ticker}: {earnings_date} ({report_time})")



def get_tickers_with_future_earnings():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''SELECT ticker FROM earnings
                 WHERE date(earnings_date) > date('now')
                 ORDER BY date(earnings_date)''')
    tickers = [row[0] for row in c.fetchall()]
    conn.close()
    return tickers

def get_next_earnings_date(ticker):
    logging.info(f"Getting next earnings date for ticker: {ticker}")
    
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('SELECT earnings_date, report_time, last_updated FROM earnings WHERE ticker = ?', (ticker,))
    result = c.fetchone()
    conn.close()
    
    if result:
        earnings_date, report_time, last_updated = result
        logging.info(f"Found existing data for {ticker}: earnings_date={earnings_date}, report_time={report_time}")
        
        now = datetime.now(timezone.utc).date()
        if earnings_date:
            earnings_date = datetime.strptime(earnings_date, '%Y-%m-%d').date()
            
            if earnings_date < now:
                logging.info(f"Stored date {earnings_date} is in the past. Updating...")
                new_date, new_report_time = fetch_earnings_data(ticker)
                if new_date:
                    update_ticker_earnings(sqlite3.connect(DB_NAME).cursor(), ticker, new_date, new_report_time)
                    return new_date
                else:
                    logging.warning(f"Failed to fetch new date for {ticker}")
            else:
                return earnings_date.strftime('%Y-%m-%d')
    
    # If we don't have data for this ticker, fetch it
    new_date, new_report_time = fetch_earnings_data(ticker)
    if new_date:
        update_ticker_earnings(sqlite3.connect(DB_NAME).cursor(), ticker, new_date, new_report_time)
        return new_date
    
    logging.info(f"No earnings date found for {ticker}")
    return None

@debug_output
def check_earnings_database_age(days=60):
    if not os.path.exists(DB_NAME):
        return True
    
    last_updated_str = local_cache.get('earnings_db_last_updated')
    if not last_updated_str:
        return True
    
    try:
        last_updated = datetime.fromisoformat(last_updated_str)
        
        # Ensure last_updated is timezone-aware
        if last_updated.tzinfo is None:
            last_updated = last_updated.replace(tzinfo=timezone.utc)
        
        # Use timezone-aware datetime.now(timezone.utc)
        now = datetime.now(pytz.UTC)
        
        return (now - last_updated) > timedelta(days=days)
    except ValueError as e:
        logging.error(f"Error parsing last_updated datetime: {e}")
        return True
    except Exception as e:
        logging.error(f"Unexpected error in check_earnings_database_age: {e}")
        return True

@debug_output
def init_earnings_database():
    logging.info("Initializing earnings database...")
    if check_earnings_database_age(days=30):
        update_earnings_database()
    else:
        logging.info("Earnings database was recently updated. Skipping full update.")

@debug_output
def get_tickers_with_upcoming_earnings(start_date, end_date):
    conn = None
    try:
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        now = datetime.now(timezone.utc)

        current_app.logger.debug(f"Querying earnings from {start_date} to {end_date}")

        # Check table statistics
        c.execute("SELECT COUNT(*) FROM earnings")
        total_rows = c.fetchone()[0]
        current_app.logger.debug(f"Total rows in earnings table: {total_rows}")

        c.execute("SELECT MIN(earnings_date), MAX(earnings_date) FROM earnings WHERE earnings_date IS NOT NULL")
        min_date, max_date = c.fetchone()
        current_app.logger.debug(f"Date range in database: from {min_date or 'N/A'} to {max_date or 'N/A'}")

        # Count matching rows
        c.execute('''
            SELECT COUNT(*) FROM earnings
            WHERE earnings_date IS NOT NULL 
            AND (
                (date(earnings_date) = ? AND report_time = 'after close')
                OR (date(earnings_date) > ? AND date(earnings_date) <= ?)
            )
        ''', (now.date().isoformat(), now.date().isoformat(), end_date.isoformat()))
        matching_rows = c.fetchone()[0]
        current_app.logger.debug(f"Rows matching date range: {matching_rows}")

        # Fetch matching tickers
        c.execute('''
            SELECT DISTINCT ticker, earnings_date, report_time FROM earnings
            WHERE earnings_date IS NOT NULL 
            AND (
                (date(earnings_date) = ? AND report_time = 'after close')
                OR (date(earnings_date) > ? AND date(earnings_date) <= ?)
            )
        ''', (now.date().isoformat(), now.date().isoformat(), end_date.isoformat()))
        results = c.fetchall()

        # Log individual results
        for ticker, date, report_time in results:
            current_app.logger.debug(f"Ticker: {ticker}, Earnings Date: {date}, Report Time: {report_time}")

        tickers = [row[0] for row in results]
        current_app.logger.info(f"Retrieved {len(tickers)} tickers with upcoming earnings")
        return tickers

    except sqlite3.Error as e:
        current_app.logger.error(f"SQLite error in get_tickers_with_upcoming_earnings: {str(e)}")
        raise
    except Exception as e:
        current_app.logger.error(f"Unexpected error in get_tickers_with_upcoming_earnings: {str(e)}")
        raise
    finally:
        if conn:
            conn.close()



@debug_output
def check_earnings_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='earnings'")
    if c.fetchone() is None:
        print("Table doesn't exist")
    else:
        print("Table exists")
        c.execute("PRAGMA table_info(earnings)")
        print(c.fetchall())
    conn.close()


@debug_output
def check_earnings_data():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM earnings")
    total_count = c.fetchone()[0]
    current_app.logger.debug(f"Total entries in earnings table: {total_count}")

    c.execute("SELECT COUNT(*) FROM earnings WHERE earnings_date IS NOT NULL")
    non_null_count = c.fetchone()[0]
    current_app.logger.debug(f"Entries with non-null earnings dates: {non_null_count}")

    c.execute("SELECT ticker, earnings_date, report_time FROM earnings WHERE earnings_date IS NOT NULL LIMIT 10")
    sample_with_dates = c.fetchall()
    current_app.logger.debug(f"Sample data with dates: {sample_with_dates}")

    c.execute("SELECT ticker, earnings_date, report_time FROM earnings WHERE earnings_date IS NULL LIMIT 10")
    sample_without_dates = c.fetchall()
    current_app.logger.debug(f"Sample data without dates: {sample_without_dates}")

    conn.close()

def check_earnings_period(period):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()

    today = datetime.now(timezone.utc).date()
    if period == 'this_week':
        start_date = today
        end_date = today + timedelta(days=(6 - today.weekday()))
    elif period == 'next_week':
        start_date = today + timedelta(days=(7 - today.weekday()))
        end_date = start_date + timedelta(days=6)
    else:
        print("Invalid period. Use 'this_week' or 'next_week'.")
        return

    c.execute('''
        SELECT ticker, earnings_date, report_time
        FROM earnings
        WHERE earnings_date BETWEEN ? AND ?
        AND is_historical = 0
        ORDER BY earnings_date, report_time
    ''', (start_date.isoformat(), end_date.isoformat()))
    results = c.fetchall()
    conn.close()

    print(f"Earnings reports for {period} ({start_date} to {end_date}):")
    for ticker, date, time in results:
        print(f"Ticker: {ticker}, Date: {date}, Time: {time}")
    print(f"Total tickers: {len(results)}")



def get_tickers_with_upcoming_earnings_for_period(start_date, end_date):
    conn = None
    try:
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        current_app.logger.info(f"Fetching earnings for period: {start_date} to {end_date}")

        # Ensure start_date and end_date are date objects
        start_date = start_date.date() if isinstance(start_date, datetime) else start_date
        end_date = end_date.date() if isinstance(end_date, datetime) else end_date

        # Get current date and time in EST
        now = datetime.now(pytz.timezone('US/Eastern'))
        current_date = now.date()
        current_time = now.time()

        # Convert start_date and end_date to string format for SQL query
        start_date_str = start_date.isoformat()
        end_date_str = end_date.isoformat()

        # Fetch matching tickers
        query = '''
        SELECT DISTINCT ticker, earnings_date, report_time FROM earnings
        WHERE earnings_date IS NOT NULL
        AND date(earnings_date) >= ?
        AND date(earnings_date) <= ?
        AND is_historical = 0
        ORDER BY date(earnings_date), report_time
        '''
        c.execute(query, (start_date_str, end_date_str))
        results = c.fetchall()

        current_app.logger.info(f"SQL Query: {query}")
        current_app.logger.info(f"Query parameters: {start_date_str}, {end_date_str}")
        current_app.logger.info(f"Number of raw results: {len(results)}")

        # Filter out tickers that have already reported
        filtered_results = []
        for ticker, date_str, report_time in results:
            er_date = datetime.strptime(date_str, "%Y-%m-%d").date()
            if start_date <= er_date <= end_date:
                if er_date > current_date:
                    filtered_results.append((ticker, date_str, report_time))
                elif er_date == current_date:
                    report_time_lower = report_time.lower()
                    if (("after" in report_time_lower or "pm" in report_time_lower) and current_time < time(16, 0)) or \
                       ("before" in report_time_lower and current_time < time(9, 30)) or \
                       ("during" in report_time_lower and current_time < time(16, 0)) or \
                       ("time not supplied" in report_time_lower and current_time < time(16, 0)):
                        filtered_results.append((ticker, date_str, report_time))

        current_app.logger.info(f"Number of filtered results: {len(filtered_results)}")
        current_app.logger.info(f"First 5 filtered results: {filtered_results[:5]}")
        return filtered_results
    finally:
        if conn:
            conn.close()


def get_next_earnings_for_ticker(ticker):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    current_date = datetime.now().date()
    one_week_ago = (current_date - timedelta(days=7)).isoformat()
    
    # First, check for the most recent earnings within the past week
    c.execute("""
        SELECT earnings_date, report_time FROM earnings
        WHERE ticker = ? AND earnings_date BETWEEN ? AND ?
        ORDER BY earnings_date DESC LIMIT 1
    """, (ticker, one_week_ago, current_date.isoformat()))
    result = c.fetchone()
    
    if not result:
        # If no recent earnings, get the next future earnings date
        c.execute("""
            SELECT earnings_date, report_time FROM earnings
            WHERE ticker = ? AND earnings_date > ?
            ORDER BY earnings_date ASC LIMIT 1
        """, (ticker, current_date.isoformat()))
        result = c.fetchone()
    
    conn.close()
    
    if result:
        date, report_time = result
        if date and report_time:
            er_date = datetime.strptime(date, "%Y-%m-%d")
            er_time = "BMO" if "before" in report_time.lower() else "AMC"
            return f"{er_date.strftime('%m/%d')} - {er_time}"
    
    return None  # Return None if no ER info is available

def add_or_update_high_score_trade(trade_data):
    logger.debug(f"Attempting to add/update trade: {trade_data}")
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        # Handle 'score' and 'pop' values
        score = int(float(trade_data.get('score', 0)))
        pop = int(trade_data.get('pop', '0').rstrip('%'))

        # Determine side based on strike prices
        side = 'call' if float(trade_data['short_strike']) < float(trade_data['long_strike']) else 'put'

        # Handle the expiration date
        expiration_date = trade_data['expiration_date']
        if not re.match(r'\d{4}-\d{2}-\d{2}', expiration_date):
            # If the date is not in YYYY-MM-DD format, try to convert it
            try:
                expiration_date = datetime.strptime(expiration_date, '%m/%d/%y').strftime('%Y-%m-%d')
            except ValueError:
                # If conversion fails, log an error and raise an exception
                logger.error(f"Invalid date format: {expiration_date}")
                raise ValueError(f"Invalid date format: {expiration_date}")

        # Check if a trade with the same ticker, expiration_date, short_strike, and long_strike exists
        c.execute('''
            SELECT id FROM high_score_trades
            WHERE ticker = ? AND expiration_date = ? AND short_strike = ? AND long_strike = ?
        ''', (trade_data['ticker'], expiration_date, trade_data['short_strike'], trade_data['long_strike']))
        existing_trade = c.fetchone()

        if existing_trade:
            # Update the existing trade
            c.execute('''
                UPDATE high_score_trades
                SET side = ?, score = ?, pop = ?, created_at = CURRENT_TIMESTAMP, is_expired = 0
                WHERE id = ?
            ''', (side, score, pop, existing_trade[0]))
            logger.info(f"Updated existing trade for {trade_data['ticker']}")
        else:
            # Insert a new trade
            c.execute('''
                INSERT INTO high_score_trades 
                (ticker, expiration_date, side, short_strike, long_strike, score, pop, created_at, is_expired)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, 0)
            ''', (trade_data['ticker'], expiration_date, side, 
                  trade_data['short_strike'], trade_data['long_strike'], score, pop))
            logger.info(f"Inserted new trade for {trade_data['ticker']}")

        conn.commit()
    except Exception as e:
        logger.error(f"Unexpected error in add_or_update_high_score_trade: {str(e)}", exc_info=True)
        conn.rollback()
        raise
    finally:
        conn.close()


def get_top_trades():
    current_app.logger.debug("Entering get_top_trades function")
    
    # Clean the leaderboard before fetching trades
    clean_leaderboard_before_display()
    current_app.logger.debug("Leaderboard cleaned")

    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute('''
        SELECT * FROM (
            SELECT *, ROW_NUMBER() OVER (
                PARTITION BY ticker, expiration_date, short_strike, long_strike
                ORDER BY score DESC, pop DESC, created_at DESC
            ) as row_num
            FROM high_score_trades
            WHERE is_expired = 0
        ) ranked
        WHERE row_num = 1
        ORDER BY score DESC, pop DESC
        LIMIT 50
        ''')
        trades = c.fetchall()
        current_app.logger.debug(f"Retrieved {len(trades)} trades from database")
        current_app.logger.debug(f"First trade (if exists): {trades[0] if trades else 'No trades'}")
        
        # Get column names
        c.execute("PRAGMA table_info(high_score_trades)")
        columns = [column[1] for column in c.fetchall()]
        
        # Convert trades to dictionaries
        trades_dict = [dict(zip(columns, trade[:-1])) for trade in trades]  # Exclude the row_num column
        return trades_dict

    except sqlite3.OperationalError as e:
        current_app.logger.error(f"SQLite error in get_top_trades: {str(e)}")
        if "no such table" in str(e):
            current_app.logger.error("high_score_trades table does not exist. Creating it now.")
            create_high_score_trades_table()
            return []
        else:
            raise
    finally:
        conn.close()


def create_high_score_trades_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute('''CREATE TABLE IF NOT EXISTS high_score_trades
                     (id INTEGER PRIMARY KEY AUTOINCREMENT,
                      ticker TEXT,
                      expiration_date TEXT,
                      side TEXT,
                      short_strike REAL,
                      long_strike REAL,
                      score INTEGER,
                      pop INTEGER,
                      created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                      is_expired INTEGER DEFAULT 0)''')
        
        # Create indexes for better query performance
        c.execute('CREATE INDEX IF NOT EXISTS idx_ticker_exp_strikes ON high_score_trades (ticker, expiration_date, short_strike, long_strike)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_score_pop ON high_score_trades (score DESC, pop DESC)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_expiration ON high_score_trades (expiration_date)')
        
        conn.commit()
        print("high_score_trades table created successfully")
    except sqlite3.Error as e:
        print(f"Error creating high_score_trades table: {e}")
        conn.rollback()
    finally:
        conn.close()

def remove_leaderboard_duplicates():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        # Begin transaction
        c.execute('BEGIN TRANSACTION')

        # Create a temporary table with unique trades, keeping only the most recent entry
        c.execute('''
            CREATE TEMPORARY TABLE temp_unique_trades AS
            SELECT *
            FROM (
                SELECT *, 
                       ROW_NUMBER() OVER (
                           PARTITION BY ticker, expiration_date, short_strike, long_strike
                           ORDER BY created_at DESC
                       ) as row_num
                FROM high_score_trades
            ) ranked
            WHERE row_num = 1
        ''')

        # Delete all rows from the original table
        c.execute('DELETE FROM high_score_trades')

        # Insert unique trades back into the original table
        c.execute('''
            INSERT INTO high_score_trades
            SELECT id, ticker, expiration_date, side, short_strike, long_strike, score, pop, created_at, is_expired
            FROM temp_unique_trades
        ''')

        # Drop the temporary table
        c.execute('DROP TABLE temp_unique_trades')

        # Commit the transaction
        conn.commit()
        
        logger.info("Successfully removed duplicates from the leaderboard")
    except sqlite3.Error as e:
        conn.rollback()
        logger.error(f"Error removing duplicates from leaderboard: {e}")
    finally:
        conn.close()

def clear_high_score_trades():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute('DELETE FROM high_score_trades')
        conn.commit()
        logging.info("High score trades table cleared successfully")
    except sqlite3.Error as e:
        logging.error(f"Error clearing high score trades table: {e}")
        conn.rollback()
    finally:
        conn.close()

def create_analyzed_trades_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS analyzed_trades
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  ticker TEXT,
                  side TEXT,
                  short_strike REAL,
                  long_strike REAL,
                  expiration_date TEXT,
                  analysis_date TEXT,
                  recommendation TEXT,
                  result TEXT,
                  closing_price REAL)''')
    conn.commit()
    conn.close()

def check_expired_trades():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    today = datetime.now(timezone.utc).date()
    
    # Fetch expired trades that haven't been evaluated yet
    c.execute('''SELECT id, ticker, side, short_strike, long_strike, expiration_date
                 FROM analyzed_trades
                 WHERE expiration_date < ? AND result IS NULL''', (today,))
    expired_trades = c.fetchall()
    
    for trade in expired_trades:
        trade_id, ticker, side, short_strike, long_strike, expiration_date = trade
        
        # Get the closing price on the Friday of expiration
        expiration_date = datetime.strptime(expiration_date, '%Y-%m-%d').date()
        friday = expiration_date - timedelta(days=expiration_date.weekday()) + timedelta(days=4)
        
        stock = yf.Ticker(ticker)
        history = stock.history(start=friday, end=friday + timedelta(days=1))
        
        if not history.empty:
            closing_price = history['Close'].iloc[0]
            
            # Determine if the trade was profitable
            if side == 'short_call':
                result = 'win' if closing_price <= short_strike else 'loss'
            elif side == 'short_put':
                result = 'win' if closing_price >= short_strike else 'loss'
            
            # Update the database
            c.execute('''UPDATE analyzed_trades
                         SET result = ?, closing_price = ?
                         WHERE id = ?''', (result, closing_price, trade_id))
    
    conn.commit()
    conn.close()

def create_analyzed_trades_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    # Check if the table already exists
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='analyzed_trades'")
    table_exists = c.fetchone() is not None
    
    if not table_exists:
        c.execute('''CREATE TABLE analyzed_trades
                     (id INTEGER PRIMARY KEY AUTOINCREMENT,
                      ticker TEXT,
                      side TEXT,
                      short_strike REAL,
                      long_strike REAL,
                      expiration_date TEXT,
                      analysis_date TEXT,
                      recommendation TEXT,
                      result TEXT,
                      closing_price REAL)''')
        conn.commit()
        print("Created analyzed_trades table")
    else:
        print("analyzed_trades table already exists")
    
    conn.close()

def clean_leaderboard_before_display():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        now = datetime.now(timezone.utc).date()
        c.execute("""
            UPDATE high_score_trades
            SET is_expired = 1
            WHERE date(expiration_date) <= ? AND is_expired = 0
        """, (now.isoformat(),))
        updated_count = c.rowcount
        conn.commit()
        logging.info(f"Updated {updated_count} trades to expired status")
    except Exception as e:
        logging.error(f"Error cleaning leaderboard: {e}")
        conn.rollback()
    finally:
        conn.close()


def init_db():
    create_earnings_table()
    create_analyzed_trades_table()
    check_analyzed_trades_table_structure()

def check_analyzed_trades_table_structure():
    conn = None
    try:
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        
        c.execute("PRAGMA table_info(analyzed_trades)")
        columns = [column[1] for column in c.fetchall()]
        
        expected_columns = ['id', 'ticker', 'side', 'short_strike', 'long_strike', 'expiration_date', 'analysis_date', 'recommendation', 'result', 'closing_price']
        
        for column in expected_columns:
            if column not in columns:
                c.execute(f"ALTER TABLE analyzed_trades ADD COLUMN {column} TEXT")
                print(f"Added missing column: {column}")
        
        conn.commit()
    except sqlite3.Error as e:
        print(f"An error occurred while checking the analyzed_trades table structure: {e}")
    finally:
        if conn:
            conn.close()

def merge_historical_data():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    # Merge historical data from historical_er table if it exists
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='historical_er'")
    if c.fetchone():
        c.execute('''INSERT OR REPLACE INTO earnings
                     (ticker, earnings_date, report_time, eps, eps_forecast, surprise, is_historical, last_updated)
                     SELECT ticker, date, report_time, eps, eps_forecast, surprise, 1, datetime('now')
                     FROM historical_er''')
        logging.info("Historical data merged into unified earnings table.")
    else:
        logging.info("No historical_er table found. Skipping historical data merge.")
    
    conn.commit()
    conn.close()
