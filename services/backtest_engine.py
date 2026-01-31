import requests
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sqlite3
from datetime import datetime, timedelta, date as date_type 
import pandas as pd
import numpy as np
from config import Config
import logging
import traceback
import numpy as np
from scipy.stats import norm
from utils.cache import local_cache

logging.basicConfig(level=logging.DEBUG)
logger = logging.getLogger(__name__)

DB_NAME = Config.EARNINGS_DB_PATH
MARKETDATA_API_KEY = Config.API_KEY

def fetch_historical_options_data(ticker, date):
    # Convert date to string if it's a datetime object
    if isinstance(date, datetime):
        date_str = date.strftime('%Y-%m-%d')
    else:
        date_str = date

    # First, check if the data is in the database
    with sqlite3.connect(DB_NAME) as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM options_data
            WHERE ticker = ? AND date = ?
        ''', (ticker, date_str))
        db_results = cursor.fetchall()
    
    if db_results:
        logger.info(f"Retrieved options data from database for {ticker} on {date_str}")
        logger.debug(f"Number of options retrieved: {len(db_results)}")
        return {
            's': 'ok',
            'underlyingPrice': [db_results[0][6]],
            'strike': [row[3] for row in db_results],
            'side': [row[4] for row in db_results],
            'delta': [row[5] for row in db_results],
            'expiration': [row[2] for row in db_results]
        }
    
    # If not in database, fetch from API
    url = f"https://api.marketdata.app/v1/options/chain/{ticker}/?format=json&date={date_str}&token={MARKETDATA_API_KEY}"
    logger.debug(f"Requesting URL: {url}")
    response = requests.get(url)
    if response.status_code == 200:
        data = response.json()
        logger.info(f"Successfully fetched data for {ticker} on {date_str}")
        
        # Store the data in the database
        if data['s'] == 'ok':
            with sqlite3.connect(DB_NAME) as conn:
                cursor = conn.cursor()
                for i in range(len(data['strike'])):
                    cursor.execute('''
                        INSERT OR REPLACE INTO options_data 
                        (ticker, date, expiration_date, strike, option_type, delta, underlying_price)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        ticker,
                        date_str,
                        data['expiration'][i],
                        data['strike'][i],
                        data['side'][i],
                        data['delta'][i],
                        data['underlyingPrice'][0]
                    ))
                conn.commit()
        
        return data
    else:
        logger.error(f"Error fetching options data: {response.status_code}")
        logger.error(f"Response content: {response.text}")
        return None

def fetch_eod_price(ticker, date):
    # Convert date to string if it's a datetime object
    if isinstance(date, datetime):
        date_str = date.strftime('%Y-%m-%d')
    else:
        date_str = date

    # First, check if the price is in the database
    with sqlite3.connect(DB_NAME) as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT price FROM historical_prices
            WHERE ticker = ? AND date = ?
        ''', (ticker, date_str))
        result = cursor.fetchone()
    
    if result:
        logger.info(f"Retrieved EOD price from database for {ticker} on {date_str}")
        return result[0]
    
    # If not in database, fetch from API
    url = f"{Config.CANDLES_URL}1D/{ticker}/?date={date_str}&token={MARKETDATA_API_KEY}"
    response = requests.get(url)
    if response.status_code == 200:
        data = response.json()
        if data['s'] == 'ok' and len(data['c']) > 0:
            price = data['c'][0]
            # Store the price in the database
            with sqlite3.connect(DB_NAME) as conn:
                cursor = conn.cursor()
                cursor.execute('''
                    INSERT OR REPLACE INTO historical_prices (ticker, date, price)
                    VALUES (?, ?, ?)
                ''', (ticker, date_str, price))
                conn.commit()
            return price
        else:
            logger.warning(f"No data available for {ticker} on {date_str}")
            return None
    else:
        logger.error(f"Error fetching EOD price for {ticker} on {date_str}: {response.status_code}")
        return None

def fetch_historical_prices(ticker, start_date, end_date, resolution='1D', use_cached=False):
    # Convert dates to strings if they're datetime objects
    if isinstance(start_date, datetime):
        start_date_str = start_date.strftime('%Y-%m-%d')
    else:
        start_date_str = start_date

    if isinstance(end_date, datetime):
        end_date_str = end_date.strftime('%Y-%m-%d')
    else:
        end_date_str = end_date

    # First, check if the prices are in the database
    with sqlite3.connect(DB_NAME) as conn:
        cursor = conn.cursor()
        cursor.execute('''
            SELECT date, price FROM historical_prices
            WHERE ticker = ? AND date BETWEEN ? AND ?
            ORDER BY date
        ''', (ticker, start_date_str, end_date_str))
        db_results = cursor.fetchall()
    
    if db_results:
        logger.info(f"Retrieved historical prices from database for {ticker}")
        return {datetime.strptime(date, '%Y-%m-%d').date(): price for date, price in db_results}
    
    # If not in database, fetch from API
    start_timestamp = int(datetime.strptime(start_date_str, '%Y-%m-%d').timestamp())
    end_timestamp = int(datetime.strptime(end_date_str, '%Y-%m-%d').timestamp())
    
    logging.info(f"Fetching historical prices for {ticker} from {start_date_str} to {end_date_str}")
    
    cache_key = f"historical_prices_{ticker}_{resolution}_{start_timestamp}_{end_timestamp}"
    cached_data = local_cache.get(cache_key)
    if cached_data and use_cached:
        logging.info(f"Returning cached historical prices for {ticker}")
        return cached_data

    url = f"{Config.CANDLES_URL}{resolution}/{ticker}/"
    headers = {
        'Authorization': f'Bearer {Config.API_KEY}',
        'accept': '*/*',
    }
    params = {
        'from': start_timestamp,
        'to': end_timestamp,
        'token': Config.API_KEY,
        'format': 'json'
    }
    if use_cached:
        params['feed'] = 'cached'

    try:
        response = requests.get(url, headers=headers, params=params)
        if response.status_code == 204 and use_cached:
            logging.info(f"No cached data available for {ticker}, fetching fresh data")
            del params['feed']
            response = requests.get(url, headers=headers, params=params)
        response.raise_for_status()
        data = response.json()

        if data['s'] != 'ok':
            logging.error(f"Error fetching historical prices for {ticker}: {data}")
            return None

        df = pd.DataFrame({
            'timestamp': pd.to_datetime(data['t'], unit='s'),
            'close': data['c']
        })
        df.set_index('timestamp', inplace=True)

        logging.info(f"Received {len(df)} historical prices for {ticker}")
        logging.info(f"Data range: from {df.index.min()} to {df.index.max()}")

        # Convert Timestamp index to string format
        result = df['close'].to_dict()
        result = {k.strftime('%Y-%m-%d'): v for k, v in result.items()}

        # Store the prices in the database
        with sqlite3.connect(DB_NAME) as conn:
            cursor = conn.cursor()
            cursor.executemany('''
                INSERT OR REPLACE INTO historical_prices (ticker, date, price)
                VALUES (?, ?, ?)
            ''', [(ticker, date, price) for date, price in result.items()])
            conn.commit()

        local_cache.set(cache_key, result)
        return result

    except requests.exceptions.RequestException as e:
        logging.error(f"Request error fetching historical price data for {ticker}: {e}")
        return None
    except KeyError as e:
        logging.error(f"Key error processing historical price data for {ticker}: {e}")
        logging.error(f"Received data: {data}")
        return None
    except Exception as e:
        logging.error(f"Unexpected error fetching historical price data for {ticker}: {e}")
        logging.error(f"Traceback: {traceback.format_exc()}")
        return None


def calculate_historical_volatility(prices, window=30):
    if len(prices) < 2:
        logger.warning("Insufficient price data to calculate volatility")
        return None
    returns = np.diff(prices) / prices[:-1]
    return np.std(returns) * np.sqrt(252)  # Annualized

def calculate_delta(S, K, T, r, sigma, option_type='call'):
    d1 = (np.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * np.sqrt(T))
    if option_type.lower() == 'call':
        return norm.cdf(d1)
    elif option_type.lower() == 'put':
        return -norm.cdf(-d1)  # Correct formula for put delta

def fetch_historical_earnings_dates(ticker, start_date, end_date):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''
        SELECT DISTINCT earnings_date
        FROM earnings
        WHERE ticker = ? AND earnings_date BETWEEN ? AND ?
        AND is_historical = 1
    ''', (ticker, start_date.strftime('%Y-%m-%d'), end_date.strftime('%Y-%m-%d')))
    results = c.fetchall()
    conn.close()
    unique_dates = set(datetime.strptime(date[0], '%Y-%m-%d') for date in results)
    logger.debug(f"Fetched unique earnings dates: {unique_dates}")
    return unique_dates

def find_closest_delta_option(options_data, target_delta, option_side):
    closest_option = None
    min_diff = float('inf')
    
    for i in range(len(options_data['optionSymbol'])):
        if options_data['side'][i].lower() == option_side.lower():
            current_delta = options_data['delta'][i]
            if current_delta is not None:
                diff = abs(abs(current_delta) - target_delta)
                if diff < min_diff:
                    min_diff = diff
                    closest_option = {
                        'strike': options_data['strike'][i],
                        'delta': current_delta
                    }
    
    return closest_option


def find_option_with_target_delta(options_data, target_delta, option_side, current_price, volatility, dte):
    logger.debug(f"Finding option with target delta {target_delta} for {option_side}")
    
    T = dte / 365
    r = 0.05
    
    relevant_options = []
    if 'strike' in options_data and 'side' in options_data:
        for strike, side in zip(options_data['strike'], options_data['side']):
            if side.lower() == option_side.lower():
                estimated_delta = calculate_delta(current_price, strike, T, r, volatility, option_type=option_side)
                relevant_options.append((strike, estimated_delta))
    else:
        logger.warning("Options data is missing 'strike' or 'side' information")
    
    logger.debug(f"Number of relevant options: {len(relevant_options)}")
    
    if not relevant_options:
        logger.warning("No relevant options found")
        return None
    
    selected_option = min(relevant_options, key=lambda x: abs(abs(x[1]) - abs(target_delta)))
    logger.debug(f"Selected option: strike={selected_option[0]}, estimated delta={selected_option[1]}")
    
    return selected_option

def backtest_monday_before_expiration(ticker, start_date, end_date, target_delta, option_side, historical_prices):
    results = []
    current_date = start_date
    while current_date <= end_date:
        if current_date.weekday() == 0:  # Monday only
            logger.debug(f"Processing Monday: {current_date}")
            expiration_date = current_date + timedelta(days=4)  # Next Friday
            options_data = fetch_historical_options_data(ticker, current_date)
            
            if options_data and options_data['s'] == 'ok':
                current_price = options_data['underlyingPrice'][0]
                
                # Calculate historical volatility
                price_window = [price for hist_date, price in historical_prices.items() 
                                if (isinstance(hist_date, str) and datetime.strptime(hist_date, '%Y-%m-%d').date() <= current_date.date() 
                                    and datetime.strptime(hist_date, '%Y-%m-%d').date() > current_date.date() - timedelta(days=30))
                                or (isinstance(hist_date, (datetime, date_type)) and hist_date <= current_date.date() 
                                    and hist_date > current_date.date() - timedelta(days=30))]
                
                if not price_window:
                    logger.warning(f"No historical prices found for {ticker} on {current_date}. Skipping this date.")
                    break  # Exit the loop if no historical prices are found

                volatility = calculate_historical_volatility(price_window)
                if volatility is None:
                    logger.warning(f"Could not calculate volatility for {ticker} on {current_date}. Skipping this date.")
                    continue
                option = find_option_with_target_delta(options_data, target_delta, option_side, current_price, volatility, dte=4)
                if option:
                    strike = option[0]
                    logger.debug(f"Selected option with strike {strike}")

                    expiration_price = fetch_eod_price(ticker, expiration_date.strftime('%Y-%m-%d'))
                    if expiration_price is not None:
                        logger.debug(f"Expiration price: {expiration_price}")
                        in_the_money = (expiration_price > strike) if option_side.lower() == 'call' else (expiration_price < strike)
                        results.append({
                            'date': current_date,  # or entry_date for earnings
                            'expiration': expiration_date,
                            'in_the_money': in_the_money,
                            'strike': strike,
                            'expiration_price': expiration_price,
                            'dte': 4  # or dte for earnings
                        })
                        logger.debug(f"Trade added: in_the_money={in_the_money}")
                    else:
                        logger.warning(f"Could not fetch EOD price for {ticker} on {expiration_date}. Skipping this trade.")


                else:
                    logger.warning(f"Could not find suitable option for {ticker} on {current_date}")
            else:
                logger.warning(f"No valid options data found for {ticker} on {current_date}")
        
        current_date += timedelta(days=1)
    logger.debug(f"Total Monday trades for {ticker}: {len(results)}")
    return results

def backtest_day_before_earnings(ticker, start_date, end_date, target_delta, option_side, historical_prices):
    results = []
    earnings_dates = fetch_historical_earnings_dates(ticker, start_date, end_date)
    logger.debug(f"Earnings dates for backtest: {earnings_dates}")
    
    for er_date in earnings_dates:
        entry_date = er_date - timedelta(days=1)
        logger.debug(f"Processing earnings date: {er_date}, entry date: {entry_date}")
        options_data = fetch_historical_options_data(ticker, entry_date)
        
        if options_data and options_data['s'] == 'ok':
            current_price = options_data['underlyingPrice'][0]
            
            # Calculate historical volatility
            price_window = [price for hist_date, price in historical_prices.items() 
                            if (isinstance(hist_date, str) and datetime.strptime(hist_date, '%Y-%m-%d').date() <= entry_date.date() 
                                and datetime.strptime(hist_date, '%Y-%m-%d').date() > entry_date.date() - timedelta(days=30))
                            or (isinstance(hist_date, (datetime, date_type)) and hist_date <= entry_date.date() 
                                and hist_date > entry_date.date() - timedelta(days=30))]
            
            if not price_window:
                logger.warning(f"No historical prices found for {ticker} on {entry_date}. Skipping this date.")
                continue

            volatility = calculate_historical_volatility(price_window)
            if volatility is None:
                logger.warning(f"Could not calculate volatility for {ticker} on {entry_date}. Skipping this date.")
                continue
            
            # Calculate days to expiration (DTE)
            expiration_date = er_date + timedelta(days=(4 - er_date.weekday()))  # Next Friday
            dte = (expiration_date - entry_date).days
            option = find_option_with_target_delta(options_data, target_delta, option_side, current_price, volatility, dte)
            if option:
                strike = option[0]
                expiration_price = fetch_eod_price(ticker, expiration_date.strftime('%Y-%m-%d'))
                if expiration_price is not None:
                    in_the_money = (expiration_price > strike) if option_side.lower() == 'call' else (expiration_price < strike)
                    results.append({
                        'date': entry_date,
                        'expiration': expiration_date,
                        'in_the_money': in_the_money,
                        'strike': strike,
                        'expiration_price': expiration_price,
                        'dte': dte
                    })
                    logger.info(f"Trade added for {ticker} on {entry_date}: strike={strike}, expiration_price={expiration_price}, in_the_money={in_the_money}, dte={dte}")
                else:
                    logger.warning(f"Could not fetch EOD price for {ticker} on {expiration_date}")
            else:
                logger.warning(f"Could not find suitable option for {ticker} on {entry_date}")
        else:
            logger.warning(f"No valid options data found for {ticker} on {entry_date}")
    
    logger.debug(f"Total earnings trades for {ticker}: {len(results)}")
    return results



def calculate_win_rate(results, option_side):
    if not results:
        return 0
    if option_side.lower() == 'call':
        # For short calls, we win when it's not in the money
        wins = sum(1 for trade in results if not trade['in_the_money'])
    else:
        # For short puts, we win when it's not in the money
        wins = sum(1 for trade in results if not trade['in_the_money'])
    return wins / len(results)

def run_backtest(ticker, start_date, end_date, target_delta, option_side):
    logger.info(f"Starting backtest for {ticker} from {start_date} to {end_date} for {option_side} options")
    
    historical_prices = fetch_historical_prices(ticker, start_date - timedelta(days=30), end_date)
    if historical_prices is None:
        logger.error(f"Failed to fetch historical prices for {ticker}. Aborting backtest.")
        return {
            "monday_win_rate": None,
            "earnings_win_rate": None,
            "monday_trades": 0,
            "earnings_trades": 0,
            "error": "Failed to fetch historical prices"
        }

    monday_results = backtest_monday_before_expiration(ticker, start_date, end_date, target_delta, option_side, historical_prices)
    earnings_results = backtest_day_before_earnings(ticker, start_date, end_date, target_delta, option_side, historical_prices)
    
    logger.debug(f"Monday results: {monday_results}")
    logger.debug(f"Earnings results: {earnings_results}")
    
    return {
        "monday_win_rate": calculate_win_rate(monday_results, option_side),
        "earnings_win_rate": calculate_win_rate(earnings_results, option_side),
        "monday_trades": len(monday_results),
        "earnings_trades": len(earnings_results)
    }


def initialize_database():
    with sqlite3.connect(DB_NAME) as conn:
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS options_data (
                ticker TEXT,
                date DATE,
                expiration_date DATE,
                strike REAL,
                option_type TEXT,
                delta REAL,
                underlying_price REAL,
                PRIMARY KEY (ticker, date, expiration_date, strike, option_type)
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS historical_prices (
                ticker TEXT,
                date DATE,
                price REAL,
                PRIMARY KEY (ticker, date)
            )
        ''')
        conn.commit()

if __name__ == "__main__":
    import argparse
    
    # Initialize the database before parsing arguments and running the backtest
    initialize_database()
    
    parser = argparse.ArgumentParser(description="Backtest options trades")
    parser.add_argument("ticker", help="Stock ticker symbol")
    parser.add_argument("start_date", help="Start date for backtest (YYYY-MM-DD)")
    parser.add_argument("end_date", help="End date for backtest (YYYY-MM-DD)")
    parser.add_argument("--target_delta", type=float, default=0.05, help="Target delta for option selection")
    parser.add_argument("--option_side", choices=["call", "put"], required=True, help="Option side (call or put)")
    
    args = parser.parse_args()
    
    start_date = datetime.strptime(args.start_date, "%Y-%m-%d")
    end_date = datetime.strptime(args.end_date, "%Y-%m-%d")
    
    results = run_backtest(args.ticker, start_date, end_date, args.target_delta, args.option_side)
    
    if "error" in results:
        print(f"Error during backtest: {results['error']}")
    else:
        print(f"Backtest results for {args.ticker} ({args.option_side} options):")
        print(f"Monday before expiration strategy:")
        print(f"  Win rate: {results['monday_win_rate']:.2%}" if results['monday_win_rate'] is not None else "  Win rate: N/A")
        print(f"  Total trades: {results['monday_trades']}")
        print(f"Day before earnings strategy:")
        print(f"  Win rate: {results['earnings_win_rate']:.2%}" if results['earnings_win_rate'] is not None else "  Win rate: N/A")
        print(f"  Total trades: {results['earnings_trades']}")
        
        print(f"\nDebug Information:")
        print(f"Start Date: {start_date}")
        print(f"End Date: {end_date}")
        print(f"Target Delta: {args.target_delta}")
        print(f"Option Side: {args.option_side}")