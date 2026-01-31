from models import db, WatchlistItem
from flask import current_app
import logging
from sqlalchemy.exc import IntegrityError
import csv
import os
from datetime import datetime
from services.market_data import fetch_options_chain
from services.options_calculator import calculate_max_pain
from utils.string_utils import price_to_float 
from collections import defaultdict
import pandas as pd
from pushbullet import Pushbullet
from pushbullet.errors import PushbulletError
from requests.exceptions import RequestException
from services.proxy_service import proxies
import requests
import sqlite3
from config import Config
from models import db, WatchlistItem
from services.safety_score import calculate_safety_score
from sqlalchemy.sql.expression import func

PUSHBULLET_API_KEY = os.environ.get('PUSHBULLET_API_KEY')
pb = Pushbullet(Config.PUSHBULLET_API_KEY)
DB_NAME = Config.EARNINGS_DB_PATH

CSV_FILE_PATH = 'watchlist.csv'

def log_incomplete_data(incomplete_tickers, total_tickers):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    success_count = total_tickers - len(incomplete_tickers)
    
    log_entry = {
        'Timestamp': timestamp,
        'Incomplete Tickers': ', '.join(incomplete_tickers),
        'Success Count': success_count,
        'Failure Count': len(incomplete_tickers),
        'Total Tickers': total_tickers
    }
    
    log_filename = 'incomplete_data_log.csv'
    fieldnames = ['Timestamp', 'Incomplete Tickers', 'Success Count', 'Failure Count', 'Total Tickers']
    
    try:
        file_exists = os.path.isfile(log_filename)
        
        with open(log_filename, 'a', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            
            if not file_exists:
                writer.writeheader()
            
            writer.writerow(log_entry)

        print(f"Incomplete data log updated in {log_filename}. {len(incomplete_tickers)} tickers had incomplete data.")
    except Exception as e:
        print(f"Error updating incomplete data log: {e}")

    if not os.path.isfile('watchlist.csv'):
        with open('watchlist.csv', 'w', newline='') as file:
            writer = csv.writer(file)
            writer.writerow(['timestamp', 'ticker', 'side', 'short_strike', 'long_strike', 'ror', 'pop', 'ev', 'execution', 'expiration_date', 'composite_score', 'max_pain_strike', 'current_stock_price'])


def update_csv_file(items):
    fieldnames = ['timestamp', 'ticker', 'side', 'short_strike', 'long_strike', 'ror', 'pop', 'ev', 'execution', 'expiration_date', 'composite_score', 'max_pain_strike', 'current_stock_price']
    
    current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    
    with open(CSV_FILE_PATH, 'w', newline='') as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        
        for item in items:
            writer.writerow({
                'timestamp': current_time,
                'ticker': item['ticker'],
                'side': item['side'],
                'short_strike': item['short_strike'],
                'long_strike': item['long_strike'],
                'ror': item['ror'],
                'pop': item['pop'],
                'ev': item['ev'],
                'execution': item['execution'],
                'expiration_date': item['expiration_date'],
                'composite_score': item.get('composite_score', ''),
                'max_pain_strike': item.get('max_pain_strike', ''),
                'current_stock_price': item.get('current_stock_price', '')
            })
    print(f"CSV file updated at {current_time}")

def add_to_watchlist(item_data, send_notification=True):
    try:
        short_strike = price_to_float(item_data['short_strike'])
        long_strike = price_to_float(item_data['long_strike'])
        ror = price_to_float(item_data['ror'])
        pop = price_to_float(item_data['pop'])
        ev = price_to_float(item_data['ev'])
        execution = price_to_float(item_data['execution'])
        stock_price = price_to_float(item_data['stock_price'])

        existing_item = WatchlistItem.query.filter_by(
            ticker=item_data['ticker'],
            side=item_data['side'],
            short_strike=short_strike,
            long_strike=long_strike,
            expiration_date=item_data['expiration_date']
        ).first()

        if existing_item:
            if existing_item.permanently_removed:
                return None, "Item was previously removed and cannot be added"
            return None, "Item already exists in watchlist"

        options_chain, _, _ = fetch_options_chain(item_data['ticker'], item_data['expiration_date'])
        max_pain_strike = calculate_max_pain(options_chain, options_chain, stock_price)
        
        safety_data = calculate_safety_score(item_data['ticker'])
        transformed_safety_score = safety_data['transformed_score'] if safety_data else 1.0  # Default to 1.0 if not available

        composite_score = item_data['composite_score']
        if composite_score not in ['N/A', None]:
            composite_score = float(composite_score) * transformed_safety_score
            composite_score = round(composite_score, 1)

        new_item = WatchlistItem(
            ticker=item_data['ticker'],
            side=item_data['side'],
            short_strike=short_strike,
            long_strike=long_strike,
            ror=f"{ror}%",
            pop=f"{pop}%",
            ev=f"${ev:.2f}",
            execution=f"${execution:.2f}",
            expiration_date=item_data['expiration_date'],
            composite_score=composite_score,
            max_pain_strike=f"${max_pain_strike:.1f}" if max_pain_strike is not None else "N/A",
            current_stock_price=f"${stock_price:.2f}"
        )

        db.session.add(new_item)
        db.session.commit()
        logging.info(f"Added new item to watchlist: {new_item.to_dict()}")

        # Send Pushbullet notification only if send_notification is True
        if send_notification:
            try:
                side_abbr = "C" if new_item.side.lower() == "call" else "P"
                stock_price_rounded = round(stock_price, 1)
                ror_rounded = round(float(new_item.ror.rstrip('%')))
                pop_rounded = round(float(new_item.pop.rstrip('%')))
                
                title = f"{new_item.ticker}-{side_abbr}-{stock_price_rounded:.1f}/{short_strike:.2f}/{long_strike:.2f}"
                
                # Format EV with the minus sign before the dollar sign when negative
                ev_formatted = f"-${abs(ev):.2f}" if ev < 0 else f"${ev:.2f}"
                
                message = f"{ev_formatted}/"
                message += f"{round(composite_score) if composite_score not in ['N/A', None] else 'N/A'}/"
                message += f"{ror_rounded}%/{pop_rounded}%/{new_item.execution}"
                
                pb.push_note(title, message)
                logging.info(f"Sent Pushbullet notification for {new_item.ticker}")
            except PushbulletError as e:
                logging.error(f"Error sending Pushbullet notification: {e}")


        all_items = get_watchlist_items()
        update_csv_file(all_items)
        
        return new_item, "Added successfully"
    except Exception as e:
        db.session.rollback()
        logging.error(f"Error adding item to watchlist: {e}")
        return None, f"Error: {str(e)}"


def remove_from_watchlist(item_id):
    try:
        item = WatchlistItem.query.get(item_id)
        if item:
            item.permanently_removed = True
            db.session.commit()
            
            all_items = get_watchlist_items()
            update_csv_file(all_items)
            
            return True
        return False
    except Exception as e:
        db.session.rollback()
        logging.error(f"Error removing item from watchlist: {e}")
        return False
    
def remove_from_watchlist_by_details(ticker, side, short, long, expiration_date):
    try:
        item = WatchlistItem.query.filter_by(
            ticker=ticker,
            side=side,
            short_strike=price_to_float(short),
            long_strike=price_to_float(long),
            expiration_date=expiration_date
        ).first()
        
        if item:
            db.session.delete(item)
            db.session.commit()
            return True
        return False
    except Exception as e:
        db.session.rollback()
        logging.error(f"Error removing item from watchlist by details: {e}")
        return False

def clear_watchlist():
    try:
        WatchlistItem.query.delete()
        db.session.commit()
        update_csv_file([])
        return True
    except Exception as e:
        db.session.rollback()
        logging.error(f"Error clearing watchlist: {e}")
        return False


def get_watchlist_count():
    try:
        return WatchlistItem.query.count()
    except Exception as e:
        logging.error(f"Error getting watchlist count: {e}")
        return 0

def update_watchlist_item(item_id, updated_data):
    try:
        item = WatchlistItem.query.get(item_id)
        if item:
            for key, value in updated_data.items():
                setattr(item, key, value)
            db.session.commit()
            return item
        return None
    except Exception as e:
        db.session.rollback()
        logging.error(f"Error updating watchlist item: {e}")
        return None

def get_watchlist_items():
    try:
        items = WatchlistItem.query.filter_by(permanently_removed=False).all()
        logging.info(f"Retrieved {len(items)} items from the watchlist")
        return [item.to_dict() for item in items]
    except Exception as e:
        logging.error(f"Error getting watchlist items: {e}")
        return []

def check_csv_update_time():
    if os.path.exists(CSV_FILE_PATH):
        mod_time = os.path.getmtime(CSV_FILE_PATH)
        return datetime.fromtimestamp(mod_time).strftime("%Y-%m-%d %H:%M:%S")
    return "CSV file not found"


def get_active_trades():
    try:
        # Fetching all non-permanently removed items as "active" trades
        active_trades = WatchlistItem.query.filter_by(permanently_removed=False).all()
        return [trade.to_dict() for trade in active_trades]
    except Exception as e:
        logging.error(f"Error getting active trades: {e}")
        return []

def get_active_trades_info():
    url = f"{BASE_URL}/get_active_trade_ids"
    logger.info(f"Requesting active trade info from watchlist: {url}")
    try:
        response = requests.get(url)
        if response.status_code == 200:
            trades_info = response.json()
            logger.info(f"Successfully retrieved info for {len(trades_info)} active trades")
            return trades_info
        else:
            logger.error(f"Failed to get active trade info. Status code: {response.status_code}")
            return None
    except requests.exceptions.RequestException as e:
        logger.error(f"Error making request to get active trade info: {e}")
        return None


def get_all_potential_trades():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT * FROM potential_trades")
    trades = c.fetchall()
    conn.close()
    columns = ['id', 'ticker', 'side', 'short_strike', 'long_strike', 'stock_price', 'ror', 'pop', 'ev', 'execution', 'expiration_date', 'max_pain_strike', 'composite_score', 'research_date', 'next_er_date', 'next_er_time']
    return [dict(zip(columns, trade)) for trade in trades]

def get_random_potential_trade():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT * FROM potential_trades ORDER BY RANDOM() LIMIT 1")
    trade = c.fetchone()
    conn.close()
    if trade:
        columns = ['id', 'ticker', 'side', 'short_strike', 'long_strike', 'stock_price', 'ror', 'pop', 'ev', 'execution', 'expiration_date', 'max_pain_strike', 'composite_score', 'research_date', 'next_er_date', 'next_er_time']
        return dict(zip(columns, trade))
    return None

def get_trade_by_id(trade_id):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT * FROM potential_trades WHERE id = ?", (trade_id,))
    trade = c.fetchone()
    conn.close()
    if trade:
        columns = ['id', 'ticker', 'side', 'short_strike', 'long_strike', 'stock_price', 'ror', 'pop', 'ev', 'execution', 'expiration_date', 'max_pain_strike', 'composite_score', 'research_date', 'next_er_date', 'next_er_time']
        return dict(zip(columns, trade))
    return None

def get_random_trade():
    try:
        random_trade = WatchlistItem.query.filter_by(permanently_removed=False).order_by(func.random()).first()
        return random_trade.to_dict() if random_trade else None
    except Exception as e:
        logging.error(f"Error getting random trade: {e}")
        return None
