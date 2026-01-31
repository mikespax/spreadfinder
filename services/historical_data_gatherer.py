import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sqlite3
import requests
from datetime import datetime, timedelta
import pandas as pd
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from config import Config
from backtest_engine import fetch_historical_options_data, fetch_eod_price, fetch_historical_prices

# Set up logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Use the existing database
DB_NAME = Config.EARNINGS_DB_PATH

def is_weekday(date):
    return date.weekday() < 5  # Monday is 0, Friday is 4

def get_next_friday(date):
    days_ahead = 4 - date.weekday()  # 4 = Friday
    if days_ahead < 0:  # Target day already happened this week
        days_ahead += 7
    return date + timedelta(days=days_ahead)

def fetch_earnings_dates(ticker, start_date, end_date):
    conn = sqlite3.connect(DB_NAME)
    cursor = conn.cursor()
    cursor.execute('''
        SELECT earnings_date
        FROM earnings
        WHERE ticker = ? AND earnings_date BETWEEN ? AND ?
        AND is_historical = 1
    ''', (ticker, start_date.strftime('%Y-%m-%d'), end_date.strftime('%Y-%m-%d')))
    earnings_dates = [datetime.strptime(date[0], '%Y-%m-%d') for date in cursor.fetchall()]
    conn.close()
    return earnings_dates

def fetch_and_store_historical_data(ticker, start_date, end_date):
    logger.info(f"Fetching historical data for {ticker} from {start_date} to {end_date}")
    
    # Fetch earnings dates
    earnings_dates = fetch_earnings_dates(ticker, start_date, end_date)
    logger.info(f"Found {len(earnings_dates)} earnings dates for {ticker}")

    current_date = start_date
    while current_date <= end_date:
        if current_date.weekday() == 0:  # Monday
            # Fetch Monday options data
            options_data = fetch_historical_options_data(ticker, current_date)
            if options_data and options_data['s'] == 'ok':
                logger.info(f"Stored Monday options data for {ticker} on {current_date}")

            # Fetch Friday EOD price
            friday = get_next_friday(current_date)
            eod_price = fetch_eod_price(ticker, friday)
            if eod_price is not None:
                logger.info(f"Stored Friday EOD price for {ticker} on {friday}")

        # Check if the next day is an earnings date
        next_day = current_date + timedelta(days=1)
        if next_day in earnings_dates:
            # Fetch options data for the day before earnings
            options_data = fetch_historical_options_data(ticker, current_date)
            if options_data and options_data['s'] == 'ok':
                logger.info(f"Stored pre-earnings options data for {ticker} on {current_date}")

            # Fetch Friday EOD price (for determining if option ended in the money)
            friday = get_next_friday(next_day)
            eod_price = fetch_eod_price(ticker, friday)
            if eod_price is not None:
                logger.info(f"Stored post-earnings Friday EOD price for {ticker} on {friday}")

        current_date += timedelta(days=1)

    # Fetch historical prices (this will get all the necessary EOD prices)
    historical_prices = fetch_historical_prices(ticker, start_date, end_date, use_cached=False)
    if historical_prices:
        logger.info(f"Successfully fetched and stored historical prices for {ticker}")
    else:
        logger.error(f"Failed to fetch historical prices for {ticker}")

def process_stock(ticker, start_date, end_date):
    try:
        fetch_and_store_historical_data(ticker, start_date, end_date)
        logger.info(f"Completed processing {ticker}")
    except Exception as e:
        logger.error(f"Error processing {ticker}: {str(e)}")

def main():
    # List of S&P 500 stocks (you'll need to provide this)
    sp500_stocks = ['MSFT']  # Add all 500 stocks
    
    start_date = datetime(2013, 1, 1)
    end_date = datetime.now()
    
    with ThreadPoolExecutor(max_workers=5) as executor:
        futures = [executor.submit(process_stock, ticker, start_date, end_date) for ticker in sp500_stocks]
        for future in as_completed(futures):
            future.result()

if __name__ == "__main__":
    main()
