import os
import sys
import sqlite3
from datetime import datetime, timedelta
import argparse
import json
import re
import httpx
import googleapiclient.discovery
import logging
import time
import pytz
import hashlib
from functools import lru_cache
import random
import string
import requests
import subprocess
from tabulate import tabulate
import textwrap
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from app import app
from random import uniform
from config import Config
from app import create_app
from test_ai import analyze_trade, init_s3_client
from services.options_calculator import recalculate_trade
from services.earnings_data import update_earnings_database, get_tickers_with_upcoming_earnings_for_period, check_earnings_period, get_next_earnings_for_ticker, remove_irrelevant_tickers, get_all_tickers, create_earnings_table, update_future_earnings, remove_leaderboard_duplicates, clear_high_score_trades, get_historical_er_dates, fetch_earnings_data
from utils.cache import local_cache
from openai import OpenAI
import execjs
from research_analyzer import run_research_and_analyze
import ast
from dateutil.parser import parse
from test_ai import analyze_trade
from flask import Flask, send_from_directory, render_template_string, current_app
from routes.ai_routes import get_top_trades
from services.market_data import fetch_next_earnings, fetch_stock_price, fetch_options_chain
from services.ai import parse_ai_response, fetch_stocktwits_trending_tickers
from services.watchlist_service import clear_watchlist, add_to_watchlist
from services.safety_score import (
    update_sp500_safety_metrics, create_company_safety_scores_table,
    update_company_safety_scores_table, clear_company_safety_scores,
    calculate_safety_score, get_companies_from_database, get_safety_score_debug, 
    calculate_transformed_safety_score, update_market_cap_in_db
)

DB_NAME = Config.EARNINGS_DB_PATH
gpt4o_mini_client = OpenAI(api_key=Config.GPT4O_MINI_API_KEY, base_url=Config.GPT4O_MINI_BASE_URL)
custom_logger = logging.getLogger("custom_logger")
custom_logger.setLevel(logging.INFO)
handler = logging.StreamHandler()
formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')
handler.setFormatter(formatter)
custom_logger.addHandler(handler)
BASE_URL = os.getenv('BASE_URL')
s3_client = init_s3_client()
PROJECT_ROOT = '/options'

def parse_js_object(js_str):
    # Convert JavaScript object to Python dictionary
    # Replace JavaScript object keys with string literals
    js_str = re.sub(r'(\w+):', r'"\1":', js_str)
    
    # Replace single quotes with double quotes
    js_str = js_str.replace("'", '"')
    
    # Now we can safely use json.loads
    import json
    return json.loads(js_str)

# Load your categories.js file
with open('static/categories.js', 'r') as file:
    categories_js_code = file.read()

# Use regex to extract the object content
match = re.search(r'window\.tickerCategories\s*=\s*({[\s\S]*?});', categories_js_code)
if match:
    ticker_categories_str = match.group(1)
    ticker_categories = parse_js_object(ticker_categories_str)
else:
    print("Could not find ticker categories in the file.")
    ticker_categories = {}

# Print the keys to verify
print("Available categories:", list(ticker_categories.keys()))

def test_api_connection():
    test_ticker = "AAPL"  # Use a known ticker
    url = f"{Config.EARNINGS_URL}{test_ticker}/?token={Config.API_KEY}"
    
    try:
        print(f"Testing API connection to: {url}")
        response = requests.get(url, timeout=10)
        print(f"API Response Status: {response.status_code}")
        if response.status_code == 200:
            print(f"API Response Data: {response.json()}")
        else:
            print(f"API Error Response: {response.text}")
    except Exception as e:
        print(f"API Connection Error: {str(e)}")

def add_invalid_check_column():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    try:
        # Check if column exists
        c.execute("PRAGMA table_info(earnings)")
        columns = [column[1] for column in c.fetchall()]
        
        if 'invalid_check_count' not in columns:
            c.execute("ALTER TABLE earnings ADD COLUMN invalid_check_count INTEGER DEFAULT 0")
            conn.commit()
            print("Added invalid_check_count column to earnings table")
        else:
            print("invalid_check_count column already exists")
            
    except sqlite3.Error as e:
        print(f"Error adding column: {e}")
    finally:
        conn.close()

def check_db_status():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute("SELECT COUNT(*) FROM earnings")
    total_count = c.fetchone()[0]
    
    c.execute("SELECT COUNT(*) FROM earnings WHERE earnings_date IS NOT NULL")
    future_count = c.fetchone()[0]
    
    c.execute("SELECT COUNT(*) FROM earnings WHERE earnings_date IS NOT NULL")
    past_count = c.fetchone()[0]
    
    c.execute("SELECT COUNT(*) FROM earnings WHERE earnings_date IS NULL AND earnings_date IS NULL")
    no_date_count = c.fetchone()[0]
    
    print(f"Total entries: {total_count}")
    print(f"Entries with future dates (earnings_date): {future_count}")
    print(f"Entries with past dates (earnings_date): {past_count}")
    print(f"Entries with no dates: {no_date_count}")
    
    print("\nSample entries with future dates:")
    c.execute("SELECT * FROM earnings WHERE earnings_date IS NOT NULL ORDER BY earnings_date LIMIT 5")
    for row in c.fetchall():
        print(row)
    
    print("\nSample entries with past dates:")
    c.execute("SELECT * FROM earnings WHERE earnings_date IS NOT NULL ORDER BY earnings_date DESC LIMIT 5")
    for row in c.fetchall():
        print(row)
    
    print("\nSample entries with no dates:")
    c.execute("SELECT * FROM earnings WHERE earnings_date IS NULL AND earnings_date IS NULL LIMIT 5")
    for row in c.fetchall():
        print(row)
    
    conn.close()

def update_all_earnings(tickers=None):
    if tickers is None:
        print("Fetching all tickers...")
        tickers = get_all_tickers()  # Fetch all available tickers

    print("Verifying and setting up database structure...")
    verify_database()
    create_earnings_table()
    add_new_columns_to_earnings_table()
    create_earnings_indexes()
    ensure_is_historical_column()

    total_tickers = len(tickers)
    print(f"Updating future earnings for {total_tickers} tickers...")

    for i, ticker in enumerate(tickers, 1):
        print(f"Processing {ticker} ({i}/{total_tickers})")
        update_future_earnings(ticker)
        time.sleep(1)  # Add a small delay to avoid hitting API rate limits

    print("Performing maintenance and cleanup...")
    try:
        perform_maintenance()
    except Exception as e:
        print(f"Error during maintenance: {e}")

    print("Database update completed. Summary:")
    show_database_stats()

def remove_etfs():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()

    etf_list = ["AGQ", "ARKG", "ARKK", "ASHR", "BITI", "BITO", "BITX", "BOIL", "DIA", "DPST", "DUST", "EEM", "EFA", "EMB", "ERX", "EWU", "EWZ", "FAS", "FEZ", "FXI", "GDX", "GDXJ", "GLD", "HYG", "IBB", "ICLN", "IEF", "ITB", "IVV", "IWM", "IYR", "JDST", "JETS", "JNK", "JNUG", "KOLD", "KRE", "KWEB", "LABD", "LABU", "LQD", "MSOS", "NUGT", "NVDL", "OIH", "QQQ", "RSP", "SDOW", "SLV", "SMH", "SOXL", "SOXS", "SPXL", "SPXS", "SPXU", "SPY", "SQQQ", "SSO", "SVIX", "SVXY", "TAN", "TBT", "TLT", "TMF", "TNA", "TQQQ", "TSLL", "TZA", "UCO", "UNG", "UPRO", "URA", "URNM", "USO", "UVIX", "UVXY", "VIXY", "VOO", "VXX", "WEAT", "XBI", "XHB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY", "XOP", "XRT", "YINN"]

    try:
        # Remove ETFs
        c.executemany("DELETE FROM earnings WHERE ticker = ?", [(ticker,) for ticker in etf_list])
        removed_count = c.rowcount
        conn.commit()
        logging.info(f"Removed {removed_count} ETFs from the database")
        print(f"Removed {removed_count} ETFs from the database")
    except Exception as e:
        logging.error(f"Error removing ETFs: {str(e)}")
        conn.rollback()
    finally:
        conn.close()

def force_update():
    with app.app_context():
        # Clear the last update timestamp
        local_cache.delete('earnings_db_last_updated')
        # Force update
        update_earnings_database()
    print("Forced update completed.")

def clear_db():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("DROP TABLE IF EXISTS earnings")
    conn.commit()
    conn.close()
    print("Earnings table dropped.")
    create_earnings_table()
    print("New earnings table created.")

def check_last_update():
    with app.app_context():
        last_updated = local_cache.get('earnings_db_last_updated')
        print(f"Database last updated: {last_updated}")

def update_past():
    with app.app_context():
        update_past_earnings()
    print("Past earnings update completed.")

def update_market_cap():
    updated_count = update_market_cap_in_db()
    print(f"Market cap data updated for {updated_count} tickers.")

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

def test_safety_score_calculation(ticker):
    result = calculate_safety_score(ticker)
    if result:
        print(f"Safety score for {ticker}:")
        print(f"Overall Score: {result['score']}")
        print(f"Transformed Score: {result['transformed_score']}")
        print("Component Scores:")
        for component, score in result['components'].items():
            print(f"  {component}: {score}")
        print(f"Last Updated: {result['last_updated']}")
        print("Used Averages:")
        for component, used in result['used_averages'].items():
            print(f"  {component}: {'Yes' if used else 'No'}")
    else:
        print(f"Unable to calculate safety score for {ticker}")

def create_sp500_safety_metrics_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS sp500_safety_metrics
                 (update_date DATE PRIMARY KEY,
                  market_cap_percentiles TEXT,
                  volatility_percentiles TEXT,
                  volume_percentiles TEXT,
                  beta_percentiles TEXT,
                  institutional_ownership_percentiles TEXT,
                  average_values TEXT)''')
    conn.commit()
    conn.close()

def display_sp500_metrics():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT * FROM sp500_safety_metrics ORDER BY update_date DESC LIMIT 1")
    row = c.fetchone()
    conn.close()

    if row:
        print(f"Most recent S&P 500 metrics update: {row[0]}")
        print("Market Cap Percentiles:", row[1])
        print("Volatility Percentiles:", row[2])
        print("Volume Percentiles:", row[3])
        print("Beta Percentiles:", row[4])
        print("Institutional Ownership Percentiles:", row[5])
    else:
        print("No S&P 500 metrics found in the database.")

def check_market_cap_coverage():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM company_safety_scores")
    total_tickers = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM company_safety_scores WHERE market_cap IS NOT NULL")
    tickers_with_market_cap = c.fetchone()[0]
    conn.close()
    
    coverage = (tickers_with_market_cap / total_tickers) * 100 if total_tickers > 0 else 0
    print(f"Market cap coverage: {coverage:.2f}% ({tickers_with_market_cap} out of {total_tickers} tickers)")

def print_earnings_until_next_friday():
    from services.earnings_data import get_tickers_with_upcoming_earnings_for_period
    import pytz
    from datetime import datetime, timedelta

    app = create_app('development')
    with app.app_context():
        # Get current time in EST
        est = pytz.timezone('US/Eastern')
        now = datetime.now(est)

        # Calculate this Friday
        days_until_friday = (4 - now.weekday() + 7) % 7
        this_friday = now.date() + timedelta(days=days_until_friday)

        # Calculate next Friday
        next_friday = this_friday + timedelta(days=7)

        # Set start_time to now if it's before market close, otherwise to next market open
        market_close = now.replace(hour=16, minute=0, second=0, microsecond=0)
        if now < market_close:
            start_time = now
        else:
            start_time = (now + timedelta(days=1)).replace(hour=9, minute=30, second=0, microsecond=0)

        end_time = datetime.combine(next_friday, datetime.max.time()).replace(tzinfo=est)

        # Get the results
        results = get_tickers_with_upcoming_earnings_for_period(start_time, end_time)

        print(f"Upcoming earnings from {start_time.strftime('%Y-%m-%d %H:%M:%S %Z')} to next Friday ({next_friday}):")
        for ticker, date, report_time in results:
            earnings_datetime = datetime.combine(datetime.strptime(date, '%Y-%m-%d').date(), 
                                                 datetime.min.time()).replace(tzinfo=est)
            if earnings_datetime > start_time:
                print(f"{ticker}: {date} - {report_time}")

        print(f"\nTotal tickers: {len(results)}")

def clean_leaderboard():
    now = datetime.now().date()
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("UPDATE high_score_trades SET is_expired = 1 WHERE date(expiration_date) <= ?", (now.isoformat(),))
    conn.commit()
    conn.close()

def verify_leaderboard_cleanup():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    now = datetime.now().date()
    c.execute("SELECT COUNT(*) FROM high_score_trades WHERE date(expiration_date) <= ?", (now.isoformat(),))
    expired_count = c.fetchone()[0]
    conn.close()
    print(f"Number of expired trades still on the leaderboard: {expired_count}")

def check_scheduler_status():
    with app.app_context():
        if hasattr(app, 'scheduler'):
            if app.scheduler.running:
                print(f"Scheduler is running: {app.scheduler.running}")
                jobs = app.scheduler.get_jobs()
                print(f"Total scheduled jobs: {len(jobs)}")
                for job in jobs:
                    print(f"Job: {job.name}, Next run: {job.next_run_time}")

                clean_leaderboard_job = app.scheduler.get_job('clean_leaderboard')
                if clean_leaderboard_job:
                    print(f"Leaderboard cleaning job next run: {clean_leaderboard_job.next_run_time}")
                else:
                    print("Leaderboard cleaning job not found in scheduler")
            else:
                print("Scheduler is not running")
        else:
            print("Scheduler is not initialized")

def clean_leaderboard_command():
    with app.app_context():
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        try:
            now = datetime.now().date()
            
            # Remove expired trades
            c.execute("""
                DELETE FROM high_score_trades 
                WHERE date(expiration_date) <= ?
            """, (now.isoformat(),))
            
            removed_count = c.rowcount
            conn.commit()
            
            print(f"Cleaned leaderboard: removed {removed_count} expired trades")
        except Exception as e:
            print(f"Error cleaning leaderboard: {e}")
            conn.rollback()
        finally:
            conn.close()

def check_scheduler_status():
    with app.app_context():
        if not hasattr(app, 'scheduler') or not app.scheduler.running:
            print("Scheduler is not running")
            return

        print(f"Scheduler is running: {app.scheduler.running}")
        jobs = app.scheduler.get_jobs()
        print(f"Total scheduled jobs: {len(jobs)}")
        for job in jobs:
            print(f"Job: {job.name}, Next run: {job.next_run_time}")

        clean_leaderboard_job = app.scheduler.get_job("Clean leaderboard")
        if clean_leaderboard_job:
            print(f"Leaderboard cleaning job next run: {clean_leaderboard_job.next_run_time}")
        else:
            print("Leaderboard cleaning job not found in scheduler")

def clear_high_score_trades():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute('DELETE FROM high_score_trades')
        conn.commit()
        print("High score trades table cleared successfully")
    except sqlite3.Error as e:
        print(f"Error clearing high score trades table: {e}")
        conn.rollback()
    finally:
        conn.close()

def check_sp500_safety_metrics_table_exists():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='sp500_safety_metrics'")
    exists = c.fetchone() is not None
    conn.close()
    return exists

def full_safety_score_update():
    print("Starting full safety score update...")
    
    # Clear existing safety scores
    from services.safety_score import clear_company_safety_scores
    clear_company_safety_scores()
    print("Existing safety scores cleared.")
    
    # Update S&P 500 metrics and recalculate all safety scores
    update_sp500_metrics()
    print("S&P 500 metrics updated and safety scores recalculated.")
    
    # Verify the update
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM company_safety_scores")
    total_scores = c.fetchone()[0]
    conn.close()
    
    print(f"Total safety scores updated: {total_scores}")
    print("Full safety score update completed.")

def display_safety_score(ticker):
    result = get_safety_score_debug(ticker)
    print(result['message'])

def update_safety_scores_table_schema():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("PRAGMA table_info(company_safety_scores)")
    columns = [column[1] for column in c.fetchall()]
    if 'transformed_score' not in columns:
        c.execute("ALTER TABLE company_safety_scores ADD COLUMN transformed_score REAL")
        conn.commit()
        print("Added 'transformed_score' column to company_safety_scores table")
    else:
        print("'transformed_score' column already exists in company_safety_scores table")
    conn.close()

def update_existing_safety_scores():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT ticker, overall_score FROM company_safety_scores")
    for ticker, overall_score in c.fetchall():
        transformed_score = calculate_transformed_safety_score(overall_score)
        c.execute("UPDATE company_safety_scores SET transformed_score = ? WHERE ticker = ?", 
                  (transformed_score, ticker))
    conn.commit()
    conn.close()
    print("Updated existing safety scores with transformed scores")

def verify_safety_scores():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM company_safety_scores WHERE transformed_score IS NOT NULL")
    count_with_transformed = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM company_safety_scores")
    total_count = c.fetchone()[0]
    print(f"Total safety scores: {total_count}")
    print(f"Scores with transformed values: {count_with_transformed}")
    
    c.execute("SELECT ticker, overall_score, transformed_score FROM company_safety_scores LIMIT 5")
    sample_data = c.fetchall()
    print("\nSample data:")
    for ticker, overall_score, transformed_score in sample_data:
        print(f"Ticker: {ticker}, Overall Score: {overall_score}, Transformed Score: {transformed_score}")
    
    conn.close()

def update_leaderboard_scores():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute("""
            UPDATE high_score_trades
            SET score = CASE
                WHEN score < 21 THEN MIN(score * 5, 100)
                ELSE score
            END
        """)
        
        updated_count = c.rowcount
        conn.commit()
        print(f"Updated {updated_count} trades in the leaderboard")
    except Exception as e:
        print(f"Error updating leaderboard scores: {e}")
        conn.rollback()
    finally:
        conn.close()

def check_earnings_in_range(start_date, end_date):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''
        SELECT ticker, earnings_date, report_time
        FROM earnings
        WHERE earnings_date BETWEEN ? AND ?
        ORDER BY earnings_date, report_time
    ''', (start_date, end_date))
    results = c.fetchall()
    conn.close()

    if results:
        print(f"Earnings reports found between {start_date} and {end_date}:")
        for ticker, date, time in results:
            print(f"Ticker: {ticker}, Date: {date}, Time: {time}")
    else:
        print(f"No earnings reports found between {start_date} and {end_date}")

def display_table_schema():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("PRAGMA table_info(earnings)")
    columns = c.fetchall()
    conn.close()
    
    print("Earnings table schema:")
    for column in columns:
        print(f"Column: {column[1]}, Type: {column[2]}")

def merge_er_tables():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    # Check if historical_er table exists
    c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='historical_er'")
    if c.fetchone() is None:
        print("historical_er table doesn't exist. Nothing to merge.")
        conn.close()
        return

    # Update the earnings table with data from historical_er
    c.execute('''INSERT OR REPLACE INTO earnings
                 (ticker, earnings_date, report_time, eps, eps_forecast, surprise, is_historical, last_updated, last_checked)
                 SELECT ticker, date, 'time-not-supplied', eps, eps_forecast, surprise, 1, datetime('now'), datetime('now')
                 FROM historical_er''')
    
    conn.commit()
    print("Tables merged successfully.")
    conn.close()

def update_earnings_table_structure():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    # Check current structure
    c.execute("PRAGMA table_info(earnings)")
    columns = [column[1] for column in c.fetchall()]
    
    # Add missing columns if necessary
    if 'earnings_date' not in columns:
        c.execute("ALTER TABLE earnings ADD COLUMN earnings_date TEXT")
    if 'eps' not in columns:
        c.execute("ALTER TABLE earnings ADD COLUMN eps REAL")
    if 'eps_forecast' not in columns:
        c.execute("ALTER TABLE earnings ADD COLUMN eps_forecast REAL")
    if 'surprise' not in columns:
        c.execute("ALTER TABLE earnings ADD COLUMN surprise REAL")
    if 'is_historical' not in columns:
        c.execute("ALTER TABLE earnings ADD COLUMN is_historical INTEGER")
    
    conn.commit()
    print("Earnings table structure updated.")
    conn.close()

def check_data_integrity():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute("SELECT COUNT(*) FROM historical_er")
    historical_count = c.fetchone()[0]
    print(f"Total records in historical_er table: {historical_count}")
    
    c.execute("SELECT COUNT(*) FROM earnings")
    earnings_count = c.fetchone()[0]
    print(f"Total records in earnings table: {earnings_count}")
    
    c.execute("SELECT COUNT(*) FROM earnings WHERE ticker IS NULL OR earnings_date IS NULL")
    null_count = c.fetchone()[0]
    print(f"Records with null values in important columns: {null_count}")
    
    c.execute("SELECT * FROM earnings LIMIT 5")
    sample_data = c.fetchall()
    print("Sample data from earnings table:")
    for row in sample_data:
        print(row)
    
    conn.close()

def cleanup_earnings_data():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    current_date = datetime.now().date()
    one_year_future = (current_date + timedelta(days=365)).isoformat()
    
    # Count entries before cleanup
    c.execute("SELECT COUNT(*) FROM earnings")
    total_before = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM earnings WHERE earnings_date >= ? AND is_historical = 0", (current_date.isoformat(),))
    future_before = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM earnings WHERE earnings_date < ? AND is_historical = 1", (current_date.isoformat(),))
    past_before = c.fetchone()[0]
    
    # Update historical flag for past dates
    c.execute("""
        UPDATE earnings
        SET is_historical = 1
        WHERE earnings_date < ?
    """, (current_date.isoformat(),))
    moved_to_past = c.rowcount
    
    # Update historical flag for future dates
    c.execute("""
        UPDATE earnings
        SET is_historical = 0
        WHERE earnings_date >= ? AND earnings_date <= ?
    """, (current_date.isoformat(), one_year_future))
    moved_to_future = c.rowcount
    
    # Remove duplicates
    c.execute("""
        DELETE FROM earnings
        WHERE id NOT IN (
            SELECT MIN(id)
            FROM earnings
            GROUP BY ticker, earnings_date
        )
    """)
    removed_duplicates = c.rowcount
    
    # Count entries after cleanup
    c.execute("SELECT COUNT(*) FROM earnings")
    total_after = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM earnings WHERE earnings_date >= ? AND is_historical = 0", (current_date.isoformat(),))
    future_after = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM earnings WHERE earnings_date < ? AND is_historical = 1", (current_date.isoformat(),))
    past_after = c.fetchone()[0]
    
    conn.commit()
    conn.close()
    
    print(f"Earnings data cleanup completed.")
    print(f"Before cleanup: Total: {total_before}, Future: {future_before}, Past: {past_before}")
    print(f"Updated historical flag for past dates: {moved_to_past}")
    print(f"Updated historical flag for future dates: {moved_to_future}")
    print(f"Removed duplicates: {removed_duplicates}")
    print(f"After cleanup: Total: {total_after}, Future: {future_after}, Past: {past_after}")

def display_sample_data():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    print("Sample future earnings:")
    c.execute("SELECT * FROM earnings WHERE earnings_date >= DATE('now') AND is_historical = 0 ORDER BY earnings_date LIMIT 5")
    for row in c.fetchall():
        print(row)
    
    print("\nSample past earnings:")
    c.execute("SELECT * FROM earnings WHERE earnings_date < DATE('now') AND is_historical = 1 ORDER BY earnings_date DESC LIMIT 5")
    for row in c.fetchall():
        print(row)
    
    conn.close()

def update_historical_flags():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute('''
            UPDATE earnings
            SET is_historical = 1
            WHERE earnings_date < DATE('now') AND is_historical = 0
        ''')
        updated_count = c.rowcount
        conn.commit()
        logging.info(f"Updated {updated_count} records to historical")
    except Exception as e:
        logging.error(f"Error updating historical flags: {e}")
        conn.rollback()
    finally:
        conn.close()

def verify_data_consistency():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute('''
            SELECT COUNT(*) 
            FROM earnings 
            WHERE earnings_date < DATE('now') AND is_historical = 0
        ''')
        inconsistent_count = c.fetchone()[0]
        
        c.execute('''
            SELECT COUNT(*) 
            FROM earnings 
            WHERE earnings_date >= DATE('now') AND is_historical = 1
        ''')
        inconsistent_count += c.fetchone()[0]
        
        if inconsistent_count > 0:
            logging.warning(f"Found {inconsistent_count} records with inconsistent historical flags")
        else:
            logging.info("All records have consistent historical flags")
        
        return inconsistent_count
    except Exception as e:
        logging.error(f"Error verifying data consistency: {e}")
        return 0  # Return 0 instead of None
    finally:
        conn.close()

def cleanup_old_future_dates():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        one_year_future = (datetime.now() + timedelta(days=365)).strftime('%Y-%m-%d')
        c.execute('''
            DELETE FROM earnings
            WHERE earnings_date > ? AND is_historical = 0
        ''', (one_year_future,))
        deleted_count = c.rowcount
        conn.commit()
        logging.info(f"Deleted {deleted_count} future earnings dates more than one year in the future")
    except Exception as e:
        logging.error(f"Error cleaning up old future dates: {e}")
        conn.rollback()
    finally:
        conn.close()

def perform_maintenance():
    ensure_is_historical_column()
    update_historical_flags()
    inconsistent_count = verify_data_consistency()
    if inconsistent_count > 0:
        logging.warning("Data inconsistencies found. Running cleanup...")
        cleanup_earnings_data()
    cleanup_old_future_dates()
    logging.info("Database maintenance completed")

def query_latest_er(ticker):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute('''SELECT * FROM earnings 
                 WHERE ticker = ? 
                 ORDER BY earnings_date DESC 
                 LIMIT 1''', (ticker,))
    latest_report = c.fetchone()
    print(f"Latest earnings report for {ticker}:")
    print(latest_report)
    
    conn.close()

def check_historical_data(ticker, start_date, end_date):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''SELECT * FROM earnings 
                 WHERE ticker = ? AND 
                 earnings_date BETWEEN ? AND ?
                 ORDER BY earnings_date''', 
              (ticker, start_date, end_date))
    results = c.fetchall()
    conn.close()
    print(f"Found {len(results)} records for {ticker}")
    for row in results[:5]:  # Print first 5 results
        print(row)

def show_database_stats():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute("SELECT COUNT(*) FROM earnings")
    total_records = c.fetchone()[0]
    
    c.execute("SELECT COUNT(DISTINCT ticker) FROM earnings")
    unique_tickers = c.fetchone()[0]
    
    c.execute("SELECT MIN(earnings_date), MAX(earnings_date) FROM earnings")
    date_range = c.fetchone()
    
    c.execute("SELECT ticker, COUNT(*) as count FROM earnings GROUP BY ticker ORDER BY count DESC LIMIT 5")
    top_tickers = c.fetchall()
    
    conn.close()
    
    print(f"Total records: {total_records}")
    print(f"Unique tickers: {unique_tickers}")
    print(f"Date range: {date_range[0]} to {date_range[1]}")
    print("\nTop 5 tickers by number of earnings reports:")
    for ticker, count in top_tickers:
        print(f"{ticker}: {count}")

def check_table_structure():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("PRAGMA table_info(earnings)")
    columns = c.fetchall()
    conn.close()
    print("Earnings table structure:")
    for column in columns:
        print(column)

def check_date_formats():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT ticker, earnings_date FROM earnings LIMIT 10")
    results = c.fetchall()
    conn.close()
    print("Sample date formats:")
    for row in results:
        print(row)

def inspect_database_content():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute("SELECT COUNT(DISTINCT ticker) FROM earnings")
    unique_tickers = c.fetchone()[0]
    
    c.execute("SELECT ticker, COUNT(*) as count FROM earnings GROUP BY ticker ORDER BY count DESC LIMIT 10")
    top_tickers = c.fetchall()
    
    c.execute("SELECT * FROM earnings WHERE ticker = 'AAPL' LIMIT 5")
    aapl_records = c.fetchall()
    
    conn.close()
    
    print(f"Number of unique tickers: {unique_tickers}")
    print("\nTop 10 tickers by number of records:")
    for ticker, count in top_tickers:
        print(f"{ticker}: {count}")
    
    print("\nSample AAPL records:")
    for record in aapl_records:
        print(record)

def query_er_date_range(start_date, end_date):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute('''SELECT * FROM earnings 
                 WHERE earnings_date BETWEEN ? AND ? 
                 ORDER BY earnings_date''', (start_date, end_date))
    date_range_reports = c.fetchall()
    print(f"Number of earnings reports between {start_date} and {end_date}: {len(date_range_reports)}")
    print("First 5 reports:")
    for report in date_range_reports[:5]:
        print(report)
    
    conn.close()

def update_sp500_metrics(num_companies=None):
    print(f"Updating safety metrics for {num_companies if num_companies else 'all'} companies...")
    try:
        update_sp500_safety_metrics(limit=num_companies)  # Pass num_companies as limit
        print("Safety metrics update completed.")
        
        # Verify the update
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        c.execute("SELECT * FROM sp500_safety_metrics ORDER BY update_date DESC LIMIT 1")
        result = c.fetchone()
        conn.close()
        
        if result:
            print(f"Latest update: {result[0]}")
            print(f"Market Cap percentiles: {result[1]}")
        else:
            print("No data found in sp500_safety_metrics table after update.")
    except Exception as e:
        print(f"Unexpected error updating safety metrics: {e}")
        logging.error(f"Unexpected error updating safety metrics: {e}", exc_info=True)

def migrate_earnings_data():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''INSERT INTO earnings_new (ticker, earnings_date, report_time, eps, eps_forecast, surprise, is_historical, last_updated)
                 SELECT ticker, 
                        COALESCE(earnings_date, earnings_date) as earnings_date, 
                        report_time, 
                        eps, 
                        eps_forecast, 
                        surprise, 
                        CASE WHEN earnings_date IS NOT NULL THEN 1 ELSE 0 END as is_historical,
                        last_updated
                 FROM earnings
                 WHERE COALESCE(earnings_date, earnings_date) IS NOT NULL''')
    conn.commit()
    migrated_count = c.rowcount
    conn.close()
    print(f"Migrated {migrated_count} records to the new table.")

def create_earnings_indexes():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("CREATE INDEX IF NOT EXISTS idx_ticker ON earnings (ticker)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_earnings_date ON earnings (earnings_date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_ticker_date ON earnings (ticker, earnings_date)")
    conn.commit()
    conn.close()
    print("Indexes created on 'ticker', 'earnings_date', and combined 'ticker, earnings_date' columns.")

def verify_earnings_table_structure():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("PRAGMA table_info(earnings)")
    columns = c.fetchall()
    conn.close()
    
    expected_columns = [
        ('id', 'INTEGER'), ('ticker', 'TEXT'), ('earnings_date', 'DATE'),
        ('report_time', 'TEXT'), ('eps', 'REAL'), ('eps_forecast', 'REAL'),
        ('surprise', 'REAL'), ('is_historical', 'INTEGER'), ('last_updated', 'TEXT')
    ]
    
    actual_columns = [(col[1], col[2]) for col in columns]
    
    if actual_columns == expected_columns:
        print("Earnings table structure is correct.")
    else:
        print("Earnings table structure is incorrect. Expected vs Actual:")
        for expected, actual in zip(expected_columns, actual_columns):
            if expected != actual:
                print(f"Expected: {expected}, Actual: {actual}")

def create_new_earnings_table():
    logging.info("Starting create_new_earnings_table function")
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    try:
        logging.info("Attempting to drop existing earnings table")
        c.execute("DROP TABLE IF EXISTS earnings")
        logging.info("Existing earnings table dropped successfully")
        
        logging.info("Creating new earnings table")
        c.execute('''CREATE TABLE earnings
                     (id INTEGER PRIMARY KEY AUTOINCREMENT,
                      ticker TEXT,
                      earnings_date DATE,
                      report_time TEXT,
                      last_updated TEXT)''')
        logging.info("New earnings table created successfully")
        
        logging.info("Creating index on ticker and earnings_date")
        c.execute("CREATE INDEX idx_ticker_date ON earnings (ticker, earnings_date)")
        logging.info("Index created successfully")
        
        conn.commit()
        logging.info("All changes committed to the database")
    except Exception as e:
        logging.error(f"Error in create_new_earnings_table: {str(e)}")
        conn.rollback()
    finally:
        conn.close()
    
    logging.info("create_new_earnings_table function completed")
    print("New earnings table creation process completed. Check logs for details.")

def verify_new_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("PRAGMA table_info(earnings)")
    columns = c.fetchall()
    conn.close()
    
    print("New earnings table structure:")
    for column in columns:
        print(f"Column: {column[1]}, Type: {column[2]}")

def test_new_earnings_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    # Insert test data
    c.execute('''INSERT INTO earnings (ticker, earnings_date, report_time, last_updated)
                 VALUES (?, ?, ?, ?)''', 
              ('AAPL', '2023-12-31', 'after market close', datetime.now().isoformat()))
    
    # Retrieve test data
    c.execute("SELECT * FROM earnings")
    result = c.fetchall()
    
    conn.close()
    
    print("Test data in new earnings table:")
    for row in result:
        print(row)

def get_database_summary():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute("SELECT COUNT(*) FROM earnings")
        total_records = c.fetchone()[0]
        
        c.execute("SELECT COUNT(DISTINCT ticker) FROM earnings")
        unique_tickers = c.fetchone()[0]
        
        c.execute("SELECT COUNT(*) FROM earnings WHERE is_historical = 1")
        historical_records = c.fetchone()[0]
        
        c.execute("SELECT COUNT(*) FROM earnings WHERE is_historical = 0")
        future_records = c.fetchone()[0]
        
        c.execute("SELECT MIN(earnings_date), MAX(earnings_date) FROM earnings")
        date_range = c.fetchone()
        
        return {
            "total_records": total_records,
            "unique_tickers": unique_tickers,
            "historical_records": historical_records,
            "future_records": future_records,
            "date_range": date_range
        }
    finally:
        conn.close()

def print_database_summary():
    summary = get_database_summary()
    print(f"Total records: {summary['total_records']}")
    print(f"Unique tickers: {summary['unique_tickers']}")
    print(f"Historical records: {summary['historical_records']}")
    print(f"Future records: {summary['future_records']}")
    print(f"Date range: {summary['date_range'][0]} to {summary['date_range'][1]}")

def verify_ticker_data(ticker):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute("SELECT * FROM earnings WHERE ticker = ? ORDER BY earnings_date", (ticker,))
        records = c.fetchall()
        
        print(f"Data for {ticker}:")
        for record in records:
            print(record)
        
        if not records:
            print(f"No data found for {ticker}")
    finally:
        conn.close()

def reset_and_repopulate_database():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    try:
        print("Starting database reset...")
        # Drop the existing table
        c.execute("DROP TABLE IF EXISTS earnings")
        print("Dropped earnings table")
        
        # Recreate the table with the correct structure
        c.execute('''CREATE TABLE earnings
                     (id INTEGER PRIMARY KEY AUTOINCREMENT,
                      ticker TEXT,
                      earnings_date DATE,
                      report_time TEXT,
                      eps REAL,
                      eps_forecast REAL,
                      surprise REAL,
                      is_historical INTEGER,
                      last_updated TEXT)''')
        print("Created new earnings table")
        
        # Create an index on ticker and earnings_date
        c.execute("CREATE INDEX IF NOT EXISTS idx_ticker_date ON earnings (ticker, earnings_date)")
        print("Created index")
        
        conn.commit()
        print("Database structure reset complete. Starting repopulation...")
        
        # Repopulate the database - add debug before and after
        print("Calling update_earnings_database()...")
        update_earnings_database()
        print("update_earnings_database() completed successfully")
        
    except sqlite3.Error as e:
        print(f"Database error occurred: {e}")
        conn.rollback()
    except Exception as e:
        print(f"Unexpected error occurred: {e}")
    finally:
        conn.close()
        print("Database connection closed")

def verify_database():
    try:
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='earnings'")
        if c.fetchone() is None:
            print("Earnings table does not exist. It will be created.")
        else:
            print("Earnings table exists.")
        conn.close()
    except sqlite3.Error as e:
        print(f"Database error: {e}")
        sys.exit(1)

def analyze_ticker_distribution():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("""
        SELECT ticker, COUNT(*) as count
        FROM earnings
        GROUP BY ticker
        ORDER BY count DESC
        LIMIT 10
    """)
    results = c.fetchall()
    conn.close()
    print("Top 10 tickers by number of entries:")
    for ticker, count in results:
        print(f"{ticker}: {count} entries")

def call_ai_for_final_recommendation(prompt):
    """
    Sends trade analyses to AI for final recommendation with strict JSON format requirements
    """
    # Structure the prompt to require JSON response
    structured_prompt = f"""Please analyze the following trades and provide a recommendation in this exact JSON format:
    {{
        "confidence_score": <0-100>,
        "emoji_recommendation": "👍" or "👎",
        "analysis": "<detailed analysis>",
        "category_scores": {{
            "market_conditions_technical": <0-20>,
            "fundamental_analysis": <0-20>,
            "sentiment_analysis": <0-20>,
            "risk_assessment": <0-20>,
            "strategy_execution": <0-20>
        }}
    }}

    Trade Analyses:
    {prompt}

    IMPORTANT: Respond ONLY with valid JSON in the specified format.
    """

    logging.info(f"Sending structured prompt to GPT-4o mini: {structured_prompt[:500]}...")

    try:
        response = gpt4o_mini_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "You are a financial analyst that provides trade recommendations in strict JSON format."},
                {"role": "user", "content": structured_prompt}
            ],
            response_format={"type": "json_object"},  # Force JSON response
            max_tokens=1000
        )
        
        response_text = response.choices[0].message.content
        logging.info(f"Raw AI response: {response_text}")
        
        return parse_ai_response(response_text, "GPT-4o mini")

    except Exception as e:
        logging.error(f"AI call failed: {str(e)}", exc_info=True)
        return {
            "model": "GPT-4o mini",
            "confidence_score": 0,
            "emoji_recommendation": "N/A",
            "analysis": f"AI Error: {str(e)}",
            "category_scores": {
                "market_conditions_technical": 0,
                "fundamental_analysis": 0,
                "sentiment_analysis": 0,
                "risk_assessment": 0,
                "strategy_execution": 0
            }
        }

def verify_new_structure():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM earnings_new")
    total_count = c.fetchone()[0]
    c.execute("SELECT COUNT(DISTINCT ticker) FROM earnings_new")
    unique_tickers = c.fetchone()[0]
    c.execute("SELECT ticker, COUNT(*) as count FROM earnings_new GROUP BY ticker ORDER BY count DESC LIMIT 5")
    top_tickers = c.fetchall()
    conn.close()
    print(f"Total records in new table: {total_count}")
    print(f"Unique tickers in new table: {unique_tickers}")
    print("Top 5 tickers by number of earnings reports:")
    for ticker, count in top_tickers:
        print(f"{ticker}: {count}")

def add_new_columns_to_earnings_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    try:
        # Check existing columns
        c.execute("PRAGMA table_info(earnings)")
        existing_columns = [column[1] for column in c.fetchall()]
        
        # Add invalid_check_count column if it doesn't exist
        if 'invalid_check_count' not in existing_columns:
            c.execute("ALTER TABLE earnings ADD COLUMN invalid_check_count INTEGER DEFAULT 0")
            print("Added 'invalid_check_count' column to earnings table")
        else:
            print("'invalid_check_count' column already exists")
        
        # Add last_updated column if it doesn't exist
        if 'last_updated' not in existing_columns:
            c.execute("ALTER TABLE earnings ADD COLUMN last_updated TEXT")
            print("Added 'last_updated' column to earnings table")
        else:
            print("'last_updated' column already exists")
        
        # Create indexes
        c.execute("CREATE INDEX IF NOT EXISTS idx_earnings_date ON earnings(earnings_date)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_last_updated ON earnings(last_updated)")
        print("Created or confirmed indexes on earnings_date and last_updated")
        
        conn.commit()
        print("Database update completed successfully")
    except sqlite3.Error as e:
        print(f"An error occurred: {e}")
        conn.rollback()
    finally:
        conn.close()

def add_daily_cleanup_job():
    scheduler.add_job(
        func=lambda: run_job_with_app_context(current_app, clean_leaderboard),
        trigger="cron",
        hour=16,
        minute=5,
        timezone=timezone('US/Eastern'),
        name="Daily Clean leaderboard",
        id="daily_clean_leaderboard"
    )

def clean_leaderboard_before_display():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        now = datetime.now().date()
        c.execute("""
            UPDATE high_score_trades
            SET is_expired = 1
            WHERE date(expiration_date) <= ?
        """, (now.isoformat(),))
        updated_count = c.rowcount
        conn.commit()
        print(f"Updated {updated_count} trades to expired status")
    except Exception as e:
        print(f"Error cleaning leaderboard: {e}")
        conn.rollback()
    finally:
        conn.close()

def display_active_trades():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute("SELECT * FROM high_score_trades WHERE is_expired = 0 ORDER BY score DESC")
        trades = c.fetchall()
        for trade in trades:
            print(trade)
    finally:
        conn.close()

def add_is_expired_flag():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("ALTER TABLE high_score_trades ADD COLUMN is_expired INTEGER DEFAULT 0")
    conn.commit()
    conn.close()

def rename_earnings_tables():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("ALTER TABLE earnings RENAME TO earnings_old")
    c.execute("ALTER TABLE earnings_new RENAME TO earnings")
    conn.commit()
    conn.close()
    print("Tables renamed: 'earnings' is now 'earnings_old', and 'earnings_new' is now 'earnings'.")

def display_date_statistics():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    c.execute("SELECT MIN(earnings_date), MAX(earnings_date) FROM earnings WHERE earnings_date IS NOT NULL")
    min_next, max_next = c.fetchone()
    
    c.execute("SELECT MIN(earnings_date), MAX(earnings_date) FROM earnings WHERE earnings_date IS NOT NULL")
    min_report, max_report = c.fetchone()
    
    print(f"Next earnings date range: {min_next} to {max_next}")
    print(f"Report date range: {min_report} to {max_report}")
    
    c.execute("SELECT earnings_date, COUNT(*) FROM earnings WHERE earnings_date IS NOT NULL GROUP BY earnings_date ORDER BY COUNT(*) DESC LIMIT 5")
    print("\nMost common next earnings dates:")
    for date, count in c.fetchall():
        print(f"{date}: {count} entries")
    
    c.execute("SELECT earnings_date, COUNT(*) FROM earnings WHERE earnings_date IS NOT NULL GROUP BY earnings_date ORDER BY COUNT(*) DESC LIMIT 5")
    print("\nMost common report dates:")
    for date, count in c.fetchall():
        print(f"{date}: {count} entries")
    
    conn.close()

def rename_old_earnings_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("ALTER TABLE earnings RENAME TO old_earnings")
    conn.commit()
    conn.close()
    print("Existing earnings table renamed to old_earnings.")

def add_invalid_check_count_column():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        # Check if the column already exists
        c.execute("PRAGMA table_info(earnings)")
        columns = [column[1] for column in c.fetchall()]
        
        if 'invalid_check_count' not in columns:
            c.execute("ALTER TABLE earnings ADD COLUMN invalid_check_count INTEGER DEFAULT 0")
            logging.info("Added 'invalid_check_count' column to earnings table")
        else:
            logging.info("'invalid_check_count' column already exists in earnings table")
        
        conn.commit()
    except sqlite3.Error as e:
        logging.error(f"Error adding 'invalid_check_count' column: {e}")
        conn.rollback()
    finally:
        conn.close()

def test_earnings_fetch():
    test_ticker = "AAPL"
    print(f"\n=== Testing earnings fetch for {test_ticker} ===")
    
    from services.earnings_data import fetch_earnings_data
    date, time, status = fetch_earnings_data(test_ticker)
    
    print(f"\nResults:")
    print(f"Status: {status}")
    print(f"Date: {date}")
    print(f"Time: {time}")
    
    if date:
        print("Successfully fetched earnings date!")
    else:
        print("Failed to fetch earnings date - checking raw API response...")
        url = f"{Config.EARNINGS_URL}{test_ticker}/?token={Config.API_KEY}"
        response = requests.get(url)
        print(f"\nRaw API response ({response.status_code}):")
        print(json.dumps(response.json(), indent=2))

def check_earnings_for_ticker(ticker, start_date, end_date):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''
        SELECT ticker, earnings_date, report_time
        FROM earnings
        WHERE ticker = ? AND earnings_date BETWEEN ? AND ?
        ORDER BY earnings_date, report_time
    ''', (ticker, start_date, end_date))
    results = c.fetchall()
    conn.close()

    if results:
        print(f"Earnings reports found for {ticker} between {start_date} and {end_date}:")
        for ticker, date, time in results:
            print(f"Date: {date}, Time: {time}")
    else:
        print(f"No earnings reports found for {ticker} between {start_date} and {end_date}")

def drop_old_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("DROP TABLE IF EXISTS old_earnings")
    conn.commit()
    conn.close()
    print("Old earnings table dropped.")

def ensure_is_historical_column():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute("PRAGMA table_info(earnings)")
        columns = [column[1] for column in c.fetchall()]
        if 'is_historical' not in columns:
            c.execute("ALTER TABLE earnings ADD COLUMN is_historical INTEGER DEFAULT 0")
            conn.commit()
            print("Added 'is_historical' column to earnings table")
        else:
            print("'is_historical' column already exists")
    except sqlite3.Error as e:
        print(f"Error ensuring 'is_historical' column: {e}")
    finally:
        conn.close()

def get_tickers_for_next_friday_close():
    with app.app_context():
        est = pytz.timezone('US/Eastern')
        now = datetime.now(est)
        today = now.date()
        current_weekday = today.weekday()

        days_until_friday = (4 - current_weekday) % 7
        if days_until_friday == 0:
            days_until_friday = 7
        next_friday = today + timedelta(days=days_until_friday)
        end_time = datetime.combine(next_friday, datetime.max.time())  # Use end of day

        print(f"Fetching tickers with earnings from today after market close ({today}) to the close of the next Friday ({next_friday})...")

        try:
            earnings_data = get_tickers_with_upcoming_earnings_for_period(today, end_time)
        
            tickers = [ticker for ticker, _, _ in earnings_data]

            if tickers:
                print(f"Found {len(tickers)} tickers with upcoming earnings:")
                for ticker in tickers:
                    print(ticker)
                
                # Save tickers to database
                create_upcoming_earnings_table()
                save_tickers_to_db(tickers)
            else:
                print("No tickers found with upcoming earnings in the specified timeframe.")
        except Exception as e:
            logging.error(f"Error fetching tickers: {str(e)}")

    # Optionally, you can load and print the saved tickers:
    saved_tickers = load_tickers_from_db()
    print(f"\nSaved tickers ({len(saved_tickers)}):")
    for ticker in saved_tickers:
        print(ticker)

def get_next_friday():
    today = datetime.now()
    days_ahead = 4 - today.weekday()  # 4 is Friday (0 is Monday)
    if days_ahead <= 0:  # Target day already happened this week
        days_ahead += 7
    return today + timedelta(days=days_ahead)

def create_upcoming_earnings_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS upcoming_earnings
                 (ticker TEXT PRIMARY KEY)''')
    conn.commit()
    conn.close()

def save_tickers_to_db(tickers):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("DELETE FROM upcoming_earnings")  # Clear existing entries
    c.executemany("INSERT INTO upcoming_earnings (ticker) VALUES (?)",
                  [(ticker,) for ticker in tickers])
    conn.commit()
    conn.close()
    print(f"{len(tickers)} tickers saved to database")

def load_tickers_from_db():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT ticker FROM upcoming_earnings")
    tickers = [row[0] for row in c.fetchall()]
    conn.close()
    return tickers

def analyze_stored_trades(num_trades, analyze_all=False):
    if analyze_all:
        url = f"{BASE_URL}/ai/get_all_potential_trades"
    else:
        url = f"{BASE_URL}/ai/get_random_potential_trade"
    
    try:
        response = requests.get(url)
        if response.status_code == 200:
            trades = response.json() if analyze_all else [response.json()]
            
            for trade in trades:
                result = analyze_trade(trade, s3_client)
                if result:
                    print(f"Analysis for {trade['ticker']}:")
                    print(json.dumps(result, indent=2))
                else:
                    print(f"Analysis failed for {trade['ticker']}")
        else:
            print(f"Failed to retrieve trades. Status code: {response.status_code}")
    except Exception as e:
        print(f"Error analyzing trades: {e}")

def get_recent_trade_ids(limit=None):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        # Get the most recent research date
        c.execute("SELECT MAX(research_date) FROM potential_trades")
        most_recent_date = c.fetchone()[0]

        if most_recent_date:
            # Fetch trade IDs from the most recent research date
            query = """
                SELECT id FROM potential_trades 
                WHERE research_date = ? 
                ORDER BY composite_score DESC
            """
            params = (most_recent_date,)
            
            if limit:
                query += " LIMIT ?"
                params += (limit,)
            
            c.execute(query, params)
            
            trade_ids = [row[0] for row in c.fetchall()]
            
            print(f"Retrieved {len(trade_ids)} trade IDs from {most_recent_date}")
            return trade_ids
        else:
            print("No trades found in the database.")
            return []
    except sqlite3.Error as e:
        print(f"Database error: {e}")
        return []
    finally:
        conn.close()

def clean_stock_price(price_str):
    """Remove currency symbols and commas from price string and convert to float"""
    if not price_str:
        return None
    try:
        # Remove any non-numeric characters except decimal point
        cleaned = re.sub(r'[^\d.]', '', str(price_str))
        return float(cleaned)
    except (ValueError, TypeError):
        return None

def safe_float_convert(value, default=0.0):
    if isinstance(value, str):
        # Remove percentage sign, currency symbols, and commas
        value = value.replace('%', '').replace('$', '').replace(',', '').strip()
    try:
        return float(value)
    except (ValueError, TypeError):
        return default

def log_trade_analyses(trades_data, filename="trade_analyses_log.txt"):
    """Log all trade inputs and their analyses to a single file for verification"""
    with open(filename, "w") as log_file:
        log_file.write("TRADE ANALYSIS VERIFICATION LOG\n")
        log_file.write("="*40 + "\n\n")
        
        for idx, trade in enumerate(trades_data, 1):
            log_file.write(f"TRADE {idx} INPUT DATA:\n")
            log_file.write("="*30 + "\n")
            log_file.write(json.dumps(trade, indent=2))
            log_file.write("\n\n")
            
            analysis = analyze_trade(trade, s3_client)
            
            # Remove Full Prompt section from analysis_data if present
            if isinstance(analysis, dict) and 'analysis_data' in analysis:
                if 'Full Prompt' in analysis['analysis_data']:
                    analysis['analysis_data'].pop('Full Prompt', None)
            
            log_file.write(f"TRADE {idx} ANALYSIS RESULT:\n")
            log_file.write("="*30 + "\n")
            log_file.write(json.dumps(analysis, indent=2))
            log_file.write("\n\n" + "-"*40 + "\n\n")

def gpt4o_mini_analysis(prompt, gpt4o_mini_client):
    try:
        response = gpt4o_mini_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "You are a helpful assistant skilled in financial analysis and stock market predictions."},
                {"role": "user", "content": prompt},
            ],
            max_tokens=4000  # Adjust as needed
        )
        return response.choices[0].message.content
    except Exception as e:
        logging.error(f"Error in GPT-4o mini analysis: {str(e)}")
        return None

def print_upcoming_earnings(start_date, end_date):
    from services.earnings_data import get_tickers_with_upcoming_earnings_for_period
    
    # Convert string dates to datetime objects
    start_date = datetime.strptime(start_date, '%Y-%m-%d')
    end_date = datetime.strptime(end_date, '%Y-%m-%d')
    
    results = get_tickers_with_upcoming_earnings_for_period(start_date, end_date)
    
    print(f"Upcoming earnings from {start_date.date()} to {end_date.date()}:")
    for ticker, date, report_time in results:
        print(f"{ticker}: {date} - {report_time}")



def parse_ai_response(response_text, model_name):
    logging.info(f"Raw {model_name} response (first 500 chars): {response_text[:500]}...")
    
    valid_categories = [
        "market_conditions_technical",
        "fundamental_analysis",
        "sentiment_analysis",
        "risk_assessment",
        "strategy_execution"
    ]

    try:
        # Remove unwanted prompt section if present
        prompt_start = "Based on the comprehensive information provided"
        prompt_end = "IMPORTANT: Avoid special characters"
        if prompt_start in response_text and prompt_end in response_text:
            start_idx = response_text.find(prompt_start)
            end_idx = response_text.find(prompt_end) + len(prompt_end)
            response_text = response_text[:start_idx] + response_text[end_idx:]

        cleaned_response = clean_json_string(response_text)
        logging.info(f"Cleaned {model_name} response (first 500 chars): {cleaned_response[:500]}...")

        if cleaned_response.startswith("{"):
            parsed = json.loads(cleaned_response)
            
            if not isinstance(parsed, dict):
                raise ValueError(f"Parsed {model_name} response is not a dictionary. Type: {type(parsed)}")
            
            confidence_score = parsed.get('confidence_score')
            emoji_recommendation = parsed.get('emoji_recommendation')
            analysis = parsed.get('analysis')
            category_scores = parsed.get('category_scores', {})
            
            if confidence_score is not None:
                try:
                    confidence_score = int(confidence_score)
                except ValueError:
                    logging.warning(f"Invalid confidence_score from {model_name}: {confidence_score}. Setting to 0.")
                    confidence_score = 0
            else:
                confidence_score = 0
            
            if emoji_recommendation not in ['👍', '👎']:
                logging.warning(f"Invalid emoji_recommendation from {model_name}: {emoji_recommendation}. Setting to 'N/A'")
                emoji_recommendation = 'N/A'
            
            if not isinstance(analysis, str) or not analysis.strip():
                logging.warning(f"Analysis from {model_name} is empty or not a string")
                analysis = f"No analysis provided by {model_name}"
            
            category_scores = {cat: category_scores.get(cat, 0) for cat in valid_categories}
            result = {
                "model": model_name,
                "confidence_score": confidence_score,
                "emoji_recommendation": emoji_recommendation,
                "analysis": analysis,
                "category_scores": category_scores
            }
            
            logging.info(f"Successfully parsed {model_name} response: {json.dumps(result, indent=2)}")
            return result

        else:
            return {
                "model": model_name,
                "confidence_score": 0,
                "emoji_recommendation": "N/A",
                "analysis": cleaned_response,
                "category_scores": {cat: 0 for cat in valid_categories}
            }

    except json.JSONDecodeError as e:
        logging.error(f"JSON decode error in {model_name} response: {str(e)}")
    except ValueError as e:
        logging.error(f"Value error in {model_name} response: {str(e)}")
    except Exception as e:
        logging.error(f"Unexpected error parsing {model_name} response: {str(e)}")

    return {
        "model": model_name,
        "confidence_score": 0,
        "emoji_recommendation": "N/A",
        "analysis": f"Error parsing {model_name} response",
        "category_scores": {cat: 0 for cat in valid_categories}
    }

def clean_json_string(json_string):
    # Remove any non-printable characters except for newlines and emojis
    cleaned = re.sub(r'[^\x20-\x7E\n\U0001F600-\U0001F64F\U0001F300-\U0001F5FF\U0001F680-\U0001F6FF\U0001F1E0-\U0001F1FF]', '', json_string)
    
    # Find the first '{' and last '}' to extract the JSON object
    start = cleaned.find('{')
    end = cleaned.rfind('}')
    
    if start != -1 and end != -1 and start < end:
        return cleaned[start:end+1]
    else:
        # If no valid JSON object is found, wrap the entire string in curly braces
        return '{' + cleaned + '}'

def create_potential_trades_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('DROP TABLE IF EXISTS potential_trades')
    c.execute('''CREATE TABLE potential_trades
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  ticker TEXT,
                  side TEXT,
                  short_strike REAL,
                  long_strike REAL,
                  stock_price REAL,
                  ror REAL,
                  pop REAL,
                  ev REAL,
                  execution REAL,
                  expiration_date TEXT,
                  max_pain_strike REAL,
                  composite_score REAL,
                  research_date TEXT,
                  next_er_date TEXT,
                  next_er_time TEXT)''')
    conn.commit()
    conn.close()
    print("Potential trades table recreated.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Manage earnings database")
    parser.add_argument("action", choices=[
        "status", "update", "clear", "last_update", "update_past", "date_stats","show_database_stats","create_new_earnings_table","reset_and_repopulate","remove_etfs","check_scheduler_status",
        "clean_leaderboard", "create_high_score_table", "clear_high_score_trades", "update_scores","analyze_ticker_distribution","update_future_earnings","clean_leaderboard_now","display_active_trades",
        "merge_tables", "check_integrity", "query_latest", "query_date_range", "update_table_structure","verify_table_structure","verify_database","remove_irrelevant_tickers", "check_scheduler", "manual_cleanup", "add_daily_cleanup",
        "update_sp500_metrics", "display_sp500_metrics", "update_safety_scores_schema", "update_safety_scores_table","check_data_integrity","add_invalid_check_column","check_scheduler_status","add_expired_flag", "verify_cleanup","clean_leaderboard_display",
        "check_earnings", "cleanup_data", "sample_data", "print_upcoming_earnings" , "clear_safety_scores", "full_safety_score_update","migrate_earnings_data","check_earnings_for_ticker","check_earnings_period","add_market_cap_column",
        "test_safety_score", "verify_safety_scores", "show_stored_results" , "update_existing_safety_scores", "get_safety_score","verify_new_structure","maintenance","get_tickers_with_upcoming_earnings_for_period",
        "check_earnings_range", "display_schema","update_market_cap","historical_er","rename_earnings_tables","create_earnings_indexes","inspect_database","update_earnings_table","check_market_cap_column",
        "check_historical_data", "test_api", "check_table_structure", "research_and_analyze" , "check_market_cap_coverage" , "print_earnings_until_next_friday" , "analyze_random_trades" , "run_research" , "tickers_next_friday_close" , "test_fetch" , "update_all_earnings", "drop_old_table" ,"add_column","test_new_earnings_table", "verify_new_table","check_date_formats"
    ], help="Action to perform on the database")

    parser.add_argument("--num_companies", type=int, help="Number of companies to process for sp500 metrics update")
    parser.add_argument("--ticker", type=str, help="Ticker symbol for getting safety score")
    parser.add_argument("--start_date", type=str, help="Start date for earnings range check (YYYY-MM-DD)")
    parser.add_argument("--end_date", type=str, help="End date for earnings range check (YYYY-MM-DD)")
    parser.add_argument("--days", type=int, default=7, help="Number of days to check for earnings (default: 7)")
    parser.add_argument("--dry-run", action="store_true", help="Perform a dry run without making changes")
    parser.add_argument("--period", choices=['this_week', 'next_week'], help="Period to check earnings (this_week or next_week)")
    parser.add_argument("--remove-etfs", action="store_true", help="Remove ETFs from the database")
    parser.add_argument("--tickers", nargs='+', help="List of tickers to update (space-separated)")
    parser.add_argument("--analyze", choices=['one', 'all'], help="Analyze one or all recently stored trades")
    parser.add_argument("--limit", type=int, default=10, help="Number of top trades to analyze")
    parser.add_argument("--side", choices=['both', 'call', 'put'], default='both', help="Option type to consider")
    parser.add_argument("--min_pop", type=float, default=95, help="Minimum probability of profit")
    parser.add_argument("--max_pop", type=float, default=None, help="Maximum probability of profit")
    parser.add_argument("--min_ror", type=float, default=1, help="Minimum return on risk")
    parser.add_argument("--max_ror", type=float, default=50, help="Maximum return on risk")
    parser.add_argument("--min_ev", type=float, default=-0.5, help="Minimum expected value")
    parser.add_argument("--min_score", type=float, default=8, help="Minimum composite score")
    parser.add_argument("--er", action='store_true', help="Use tickers with upcoming earnings")
    parser.add_argument("--trending", action='store_true', help="Use trending tickers from Stocktwits")
    parser.add_argument("--manual_tickers", nargs='+', help="List of manual tickers to analyze")
    parser.add_argument("--exp", type=str, default=None, 
                        help="Specific expiration date(s) to use. Can be a single date (YYYY-MM-DD) "
                            "or a range (YYYY-MM-DD:YYYY-MM-DD). Only Fridays will be considered. "
                            "Use 'false' or omit for default behavior.")
    parser.add_argument("--ai", action='store_true', help="Perform AI analysis")
    parser.add_argument("--leaderboard", action='store_true', help="Use tickers from the leaderboard")
    parser.add_argument("--exclude", action="store_true", help="Exclude tickers that have reported earnings in the last week")
    parser.add_argument("--category", nargs='+', type=str, help="Select lists of tickers by category keys (e.g., 'TECH ALL')")
    parser.add_argument("--all", action="store_true", help="Include all trade combinations in the main table")
    parser.add_argument("--all_columns", action="store_true", help="Show all columns in the output table")
    parser.add_argument("--ex", nargs='+', help="List of tickers to exclude from analysis")
    args = parser.parse_args()

    # At the beginning of your main logic:
    tickers_list = []

    if args.category:
        for category in args.category:
            try:
                category_key = str(category)
                category_tickers = ticker_categories.get(category_key, [])
                if not category_tickers:
                    print(f"No tickers found for category '{category}'")
                else:
                    print(f"Found {len(category_tickers)} tickers for category '{category}'")
                    tickers_list.extend(category_tickers)
            except Exception as e:
                print(f"Error accessing ticker category '{category}': {e}")

    if args.manual_tickers:
        tickers_list.extend(args.manual_tickers)

    tickers_list = list(set(tickers_list))  # Remove duplicates
    print(f"Total unique tickers from all sources: {len(tickers_list)}")

    if args.action == "research_and_analyze":
        manual_tickers = tickers_list if args.category else args.manual_tickers
        
        # Directly assign args.side to option_type
        option_type = args.side
        
        print(f"Side argument received: {args.side}")
        print(f"Option type being used: {option_type}")
        
        run_research_and_analyze(
            num_top_trades=args.limit,
            option_type=option_type,
            min_pop=args.min_pop,
            max_pop=args.max_pop,
            min_ror=args.min_ror,
            max_ror=args.max_ror,
            min_ev=args.min_ev,
            min_score=args.min_score,
            use_er_tickers=args.er,
            use_trending_tickers=args.trending,
            use_leaderboard_tickers=args.leaderboard,
            manual_tickers=tickers_list if tickers_list else None,
            specific_expiration=args.exp,
            skip_ai_analysis=not args.ai,
            include_all_trades=args.all,
            show_all_columns=args.all_columns,
            exclude=args.ex
        )

    if args.action == "status":
        check_db_status()
    elif args.action == "analyze_ticker_distribution":
        analyze_ticker_distribution()
    elif args.action == "show_stored_results":
        display_stored_research_results()
    elif args.action == "test_fetch":
        test_earnings_fetch()
    elif args.action == "verify_new_structure":
        verify_new_structure()
    elif args.action == "print_upcoming_earnings":
        if args.start_date and args.end_date:
            print_upcoming_earnings(args.start_date, args.end_date)
        else:
            print("Please provide both start and end dates using --start_date and --end_date")
    elif args.action == "test_api":
        test_api_connection()
    elif args.action == "update":
        force_update()
    elif args.action == "create_earnings_indexes":
        create_earnings_indexes()
    elif args.action == "rename_earnings_tables":
        rename_earnings_tables()
    elif args.action == "update_all_earnings":
        update_all_earnings(args.tickers)
    elif args.action == "create_new_earnings_table":
        create_new_earnings_table()
    elif args.action == "clear":
        clear_db()
    elif args.action == "check_earnings_period":
        if args.period in ['this_week', 'next_week']:
            check_earnings_period(args.period)
        else:
            print("Please provide a valid period (this_week or next_week) using --period")
    elif args.action == "update_future_earnings":
        update_future_earnings(args.ticker)
    elif args.action == "analyze_random_trades":
        num_trades = analyze_random_trades()
        print(f"Random trade analysis completed. {num_trades} trades processed.")
    elif args.action == "inspect_database":
        inspect_database_content()
    elif args.action == "analyze_trades":
        if not args.analyze:
            print("Please specify --analyze one or --analyze all")
        else:
            conn = sqlite3.connect(DB_NAME)
            c = conn.cursor()
            c.execute("SELECT COUNT(*) FROM potential_trades")
            num_trades = c.fetchone()[0]
            conn.close()
            
            if num_trades > 0:
                analyze_stored_trades(num_trades, args.analyze == 'all')
            else:
                print("No trades found in the potential_trades table. Run research first.")
    elif args.action == "migrate_earnings_data":
        migrate_earnings_data()
    elif args.action == "date_stats":
        display_date_statistics()
    elif args.action == "check_market_cap_coverage":
        check_market_cap_coverage()
    elif args.action == "last_update":
        check_last_update()
    elif args.action == "sample_data":
        display_sample_data()
    elif args.action == "print_earnings_until_next_friday":
        print_earnings_until_next_friday()
    elif args.action == "run_research":
        num_trades = run_research_on_stored_tickers()
        if args.analyze:
            from test_ai import test_ai_analysis
            if args.analyze == 'all':
                test_ai_analysis(analyze_all=True)
            else:
                test_ai_analysis(analyze_all=False)  # Analyze only a random trade
        print(f"Research completed. {num_trades} potential trades added to watchlist.")
    elif args.action == "tickers_next_friday_close":
        get_tickers_for_next_friday_close()
    elif args.action == "check_historical_data":
        if args.ticker and args.start_date and args.end_date:
            check_historical_data(args.ticker, args.start_date, args.end_date)
        else:
            print("Please provide ticker, start_date, and end_date")
    elif args.action == "check_table_structure":
        check_table_structure()
    elif args.action == "check_date_formats":
        check_date_formats()
    elif args.action == "update_past":
        update_past()
    elif args.action == "check_scheduler_status":
        check_scheduler_status()
    elif args.action == "clean_leaderboard":
        clean_leaderboard()
    elif args.action == "create_high_score_table":
        create_high_score_trades_table()
    elif args.action == "clear_high_score_trades":
        clear_high_score_trades()
    elif args.action == "update_sp500_metrics":
        create_sp500_safety_metrics_table()
        update_sp500_metrics(args.num_companies)
    elif args.action == "historical_er":
        if args.ticker and args.start_date and args.end_date:
            results = get_historical_er_dates(args.ticker, args.start_date, args.end_date)
            if results:
                for row in results:
                    print(f"Date: {row[0]}, Time: {row[1]}, EPS: {row[2]}, Forecast: {row[3]}, Surprise: {row[4]}")
            else:
                print(f"No historical earnings data found for {args.ticker} between {args.start_date} and {args.end_date}")
        else:
            print("Please provide ticker, start_date, and end_date")
    elif args.action == "display_sp500_metrics":
        display_sp500_metrics()
    elif args.action == "update_safety_scores_table":
        from services.safety_score import update_company_safety_scores_table
        update_company_safety_scores_table()
    elif args.action == "clear_safety_scores":
        from services.safety_score import clear_company_safety_scores
        clear_company_safety_scores()
        print("Company safety scores cleared successfully.")
    elif args.action == "full_safety_score_update":
        print("Starting full safety score update...")
        clear_company_safety_scores()
        print("Existing safety scores cleared.")
        full_safety_score_update()
        print("Full safety score update completed.")
    elif args.action == "get_safety_score":
        if args.ticker:
            display_safety_score(args.ticker)
        else:
            print("Please provide a ticker symbol with --ticker")
    elif args.action == "update_safety_scores_schema":
        update_safety_scores_table_schema()
    elif args.action == "update_existing_safety_scores":
        update_existing_safety_scores()
    elif args.action == "verify_safety_scores":
        verify_safety_scores()
    elif args.action == "test_safety_score":
        if args.ticker:
            test_safety_score_calculation(args.ticker)
        else:
            print("Please provide a ticker symbol using --ticker")
    elif args.action == "update_scores":
        update_leaderboard_scores()
    elif args.action == "check_earnings_range":
        if args.start_date and args.end_date:
            check_earnings_in_range(args.start_date, args.end_date)
        else:
            print("Please provide both start and end dates using --start_date and --end_date")
    elif args.action == "display_schema":
        display_table_schema()
    elif args.action == "merge_tables":
        merge_er_tables()
    elif args.action == "update_table_structure":
        update_earnings_table_structure()
    elif args.action == "check_integrity":
        check_data_integrity()
    elif args.action == "query_latest":
        if args.ticker:
            query_latest_er(args.ticker)
        else:
            print("Please provide a ticker symbol using --ticker")
    elif args.action == "query_date_range":
        if args.start_date and args.end_date:
            query_er_date_range(args.start_date, args.end_date)
        else:
            print("Please provide both start and end dates using --start_date and --end_date")
    elif args.action == "check_earnings":
        start_date = datetime.now().date()
        end_date = start_date + timedelta(days=args.days)
        check_earnings_in_range(start_date.isoformat(), end_date.isoformat())
    elif args.action == "cleanup_data":
        cleanup_earnings_data()
    elif args.action == "show_database_stats":
        show_database_stats()
    elif args.action == "verify_table_structure":
        verify_earnings_table_structure()
    elif args.action == "update_earnings_table":
        add_new_columns_to_earnings_table()
    elif args.action == "reset_and_repopulate":
        if args.dry_run:
            print("Dry run: Would reset and repopulate the database")
        else:
            reset_and_repopulate_database()
    elif args.action == "verify_database":
        verify_database()
    elif args.action == "summary":
        print_database_summary()
    elif args.action == "check_earnings_for_ticker":
        if args.ticker and args.start_date and args.end_date:
            check_earnings_for_ticker(args.ticker, args.start_date, args.end_date)
        else:
            print("Please provide ticker, start_date, and end_date")
    elif args.action == "verify_ticker":
        if args.ticker:
            verify_ticker_data(args.ticker)
        else:
            print("Please provide a ticker using --ticker")
    elif args.action == "add_invalid_check_column":
        add_invalid_check_count_column()
    elif args.action == "remove_irrelevant_tickers":
        remove_irrelevant_tickers()
    elif args.action == "remove_etfs":
        remove_etfs()
    elif args.action == "clean_leaderboard_now":
        clean_leaderboard_command()
    elif args.action == "check_scheduler_status":
        check_scheduler_status()
    elif args.action == "update_safety_scores_table":
        from services.safety_score import add_market_cap_column
        add_market_cap_column()
        print("Updated company_safety_scores table structure")
    elif args.action == "check_market_cap_column":
        from services.safety_score import check_market_cap_column
        if check_market_cap_column():
            print("market_cap column exists in the table")
        else:
            print("market_cap column does not exist in the table")
    elif args.action == "add_market_cap_column":
        from services.safety_score import add_market_cap_column
        add_market_cap_column()
    elif args.action == "update_market_cap":
        from services.safety_score import update_market_cap_in_db
        updated_count = update_market_cap_in_db()
        print(f"Market cap data updated for {updated_count} tickers.")
    elif args.action == "clean_leaderboard_display":
        clean_leaderboard_before_display()
    elif args.action == "display_active_trades":
        display_active_trades()
    elif args.action == "rename_old_earnings_table":
        rename_old_earnings_table()
    elif args.action == "verify_new_table":
        verify_new_table()
    elif args.action == "test_new_earnings_table":
        test_new_earnings_table()