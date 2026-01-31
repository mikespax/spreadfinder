import argparse
from datetime import datetime, timedelta, date
import logging
import sys
import os
import json
import random
import functools
from scipy.stats import norm

# Add the parent directory to the Python path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app  # Import your Flask app
from watchlist_service import get_watchlist_items, get_active_trades, get_trade_by_id
from backtest_engine import (
    calculate_historical_volatility, 
    calculate_delta, 
    fetch_historical_prices, 
    run_backtest, 
    fetch_historical_options_data
)
from scipy.stats import norm
from services.market_data import fetch_options_chain
import numpy as np

logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def force_debug_log(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        original_level = logger.getEffectiveLevel()
        logger.setLevel(logging.DEBUG)
        try:
            return func(*args, **kwargs)
        finally:
            logger.setLevel(original_level)
    return wrapper

def calculate_delta(S, K, T, r, sigma, option_type='call'):
    d1 = (np.log(S / K) + (r + 0.5 * sigma ** 2) * T) / (sigma * np.sqrt(T))
    if option_type.lower() == 'call':
        return norm.cdf(d1)
    elif option_type.lower() == 'put':
        return -norm.cdf(-d1)

def get_option_delta(ticker, expiration_date, strike_price, option_type, start_date, current_date):
    historical_prices = fetch_historical_prices(ticker, start_date, current_date)
    if historical_prices is None:
        logger.error(f"Failed to fetch historical prices for {ticker}")
        return None

    price_list = list(historical_prices.values())
    volatility = calculate_historical_volatility(price_list)
    if volatility is None:
        logger.warning(f"Could not calculate volatility for {ticker}")
        return None

    current_price = price_list[-1]
    expiration_date = datetime.strptime(expiration_date, '%Y-%m-%d').date()
    current_date = datetime.strptime(current_date, '%Y-%m-%d').date()
    days_to_expiration = (expiration_date - current_date).days
    T = max(days_to_expiration, 1) / 365  # Ensure T is not zero
    r = 0.05  # Default risk-free rate

    delta = calculate_delta(current_price, strike_price, T, r, volatility, option_type)
    return delta

def find_closest_delta_option(options_data, target_delta, option_side):
    closest_option = None
    min_diff = float('inf')
    
    logger.debug(f"Finding closest option to delta {target_delta} for {option_side}")
    
    for i in range(len(options_data['strike'])):
        if options_data['side'][i].lower() == option_side.lower():
            current_delta = options_data['delta'][i]
            if current_delta is not None and current_delta != 'null':
                try:
                    current_delta = float(current_delta)
                    diff = abs(abs(current_delta) - target_delta)
                    logger.debug(f"Option: Strike={options_data['strike'][i]}, Delta={current_delta}, Diff={diff}")
                    if diff < min_diff:
                        min_diff = diff
                        closest_option = {
                            'strike': options_data['strike'][i],
                            'delta': current_delta
                        }
                except ValueError:
                    logger.warning(f"Invalid delta value: {current_delta}")
    
    if closest_option:
        logger.debug(f"Closest option found: Strike={closest_option['strike']}, Delta={closest_option['delta']}")
    else:
        logger.debug("No suitable option found")
    
    return closest_option

@force_debug_log
def find_option_delta(options_data, strike, option_side):
    logger.debug(f"Searching for option with strike {strike} and side {option_side}")
    logger.debug(f"Available strikes: {options_data['strike'][:10]}...")
    logger.debug(f"Available sides: {options_data['side'][:10]}...")
    logger.debug(f"Available deltas: {options_data['delta'][:10]}...")
    logger.debug(f"Strike range: {min(options_data['strike'])} to {max(options_data['strike'])}")
    
    closest_strike = None
    closest_index = None
    min_diff = float('inf')
    
    for i, current_strike in enumerate(options_data['strike']):
        if options_data['side'][i] == option_side[0]:  # Match 'c' with 'call' or 'p' with 'put'
            diff = abs(current_strike - strike)
            if diff < min_diff:
                min_diff = diff
                closest_strike = current_strike
                closest_index = i
    
    if closest_index is not None:
        logger.debug(f"Found closest strike: {closest_strike}")
        current_delta = options_data['delta'][closest_index]
        
        if current_delta is not None and current_delta != 0:
            logger.debug(f"Using provided delta: {current_delta}")
            return current_delta, closest_strike
        else:
            logger.debug("Delta is None or 0, estimating delta")
            S = options_data['underlyingPrice']
            K = closest_strike
            T = options_data['dte'] / 365  # Convert DTE to years
            r = 0.05  # Assume 5% risk-free rate
            sigma = 0.3  # Assume 30% volatility (you may want to calculate this)
            estimated_delta = calculate_delta(S, K, T, r, sigma, option_side)
            logger.debug(f"Estimated delta: {estimated_delta}")
            return estimated_delta, closest_strike
    
    logger.warning(f"No suitable option found for strike {strike} and side {option_side}")
    return None, None


def get_last_business_day(d):
    while d.weekday() > 4:  # 5 = Saturday, 6 = Sunday
        d -= timedelta(days=1)
    return d

@force_debug_log
def backtest_trades(trades, timeframe):
    end_date = get_last_business_day(datetime.now().date() - timedelta(days=1))
    start_date = end_date - timedelta(days=int(timeframe[:-1]) * {'d': 1, 'w': 7, 'm': 30, 'y': 365}[timeframe[-1]])
    
    # Extend the start date by 30 days to ensure we have enough historical data
    extended_start_date = start_date - timedelta(days=30)
    
    end_date_str = end_date.strftime('%Y-%m-%d')
    start_date_str = start_date.strftime('%Y-%m-%d')
    extended_start_date_str = extended_start_date.strftime('%Y-%m-%d')
    
    results = []
    for item in trades:
        ticker = item['ticker']
        strike = float(item['short_strike'])
        side = 'put' if item['side'].lower() == 'short_put' else 'call'
        expiration_date = datetime.strptime(item['expiration_date'], '%Y-%m-%d').date()
        
        logger.debug(f"Processing trade: Ticker={ticker}, Strike={strike}, Side={side}, Expiration={expiration_date}")
        logger.debug(f"Backtest period: {extended_start_date_str} to {end_date_str}")
        
        # Fetch current options chain data
        api_url = f"https://api.marketdata.app/v1/options/chain/{ticker}/?format=json&expiration={item['expiration_date']}&human=true&token=YOUR_API_TOKEN"
        logger.info(f"Fetching options data from: {api_url}")
        options_data, _, _ = fetch_options_chain(ticker, item['expiration_date'])
        
        logger.debug(f"Options data type: {type(options_data)}")
        if isinstance(options_data, dict):
            logger.debug(f"Options data keys: {options_data.keys()}")
            logger.debug(f"Number of options: {len(options_data['Symbol'])}")
        else:
            logger.debug(f"Options data: {options_data}")
        
        if not isinstance(options_data, dict):
            logger.warning(f"Invalid options data format for {ticker}. Skipping this trade.")
            continue
        
        # Convert the options data to the expected format
        def extract_option_side(symbol):
            try:
                # Extract the side based on the 'C' or 'P' in the symbol
                return 'c' if 'C' in symbol else 'p'
            except IndexError:
                logger.warning(f"Unable to extract option side from symbol: {symbol}")
                return None

        converted_options_data = {
            's': 'ok',
            'strike': options_data.get('Strike', []),
            'side': [extract_option_side(s) for s in options_data.get('Symbol', [])],
            'delta': options_data.get('Delta', []),
            'underlyingPrice': options_data.get('Underlying Price', [None])[0],
            'dte': (expiration_date - end_date).days
        }
        
        # Log information about the options
        call_count = sum(1 for s in converted_options_data['side'] if s == 'c')
        put_count = sum(1 for s in converted_options_data['side'] if s == 'p')
        logger.info(f"Total options: {len(converted_options_data['side'])}, Calls: {call_count}, Puts: {put_count}")
        
        # Remove any options where we couldn't determine the side
        valid_options = [(s, i, d) for s, i, d in zip(converted_options_data['strike'], converted_options_data['side'], converted_options_data['delta']) if i is not None]
        
        if not valid_options:
            logger.warning(f"No valid options found for {ticker}. Skipping this trade.")
            continue
        
        converted_options_data['strike'], converted_options_data['side'], converted_options_data['delta'] = zip(*valid_options)
        
        logger.debug(f"Converted options data: strikes={converted_options_data['strike'][:5]}...")
        logger.debug(f"Converted options data: sides={converted_options_data['side'][:5]}...")
        logger.debug(f"Converted options data: deltas={converted_options_data['delta'][:5]}...")
        logger.debug(f"Underlying Price: {converted_options_data['underlyingPrice']}")
        
        # Check if we have options for the desired side
        available_sides = set(converted_options_data['side'])
        logger.info(f"Available option sides: {available_sides}")
        
        if side[0] not in available_sides:
            logger.warning(f"No {side} options available for {ticker}. Available sides: {available_sides}")
            continue
        

        # Find the delta for the specific strike and side
        delta, closest_strike = find_option_delta(converted_options_data, strike, side)
        
        if delta is None:
            logger.warning(f"Could not find or estimate delta for {ticker} with strike {strike} and side {side}. Skipping this trade.")
            continue
        
        logger.info(f"Using delta {delta} for {ticker} with strike {closest_strike} (original: {strike})")
        
        # Run the backtest
        logger.info(f"Running backtest for {ticker}")
        # Convert date objects to datetime objects at midnight
        extended_start_datetime = datetime.combine(extended_start_date, datetime.min.time())
        end_datetime = datetime.combine(end_date, datetime.min.time())
        
        # Use the extended start date for the backtest
        backtest_result = run_backtest(ticker, extended_start_datetime, end_datetime, abs(delta), side)
        
        
        if isinstance(backtest_result, dict) and 'error' in backtest_result:
            logger.error(f"Error running backtest for {ticker}: {backtest_result['error']}")
        else:
            logger.info(f"Backtest completed for {ticker}")
            results.append({
                'ticker': ticker,
                'result': backtest_result,
                'backtest_period': {
                    'start': start_date_str,  # Use the original start date for reporting
                    'end': end_date_str
                },
                'delta': delta,
                'original_strike': strike,
                'used_strike': closest_strike
            })
    
    return results


def parse_backtest_results(result_string):
    lines = result_string.strip().split('\n')
    parsed_result = {}
    for line in lines:
        if ':' in line:
            key, value = line.split(':', 1)
            parsed_result[key.strip()] = value.strip()
    return parsed_result

def list_active_trades():
    with app.app_context():
        trades = get_active_trades()
        print("Active Trade IDs and Tickers:")
        for trade in trades:
            print(f"ID: {trade['id']} - Ticker: {trade['ticker']} - Strike: {trade['short_strike']} - Side: {trade['side']} - Expiration: {trade['expiration_date']}")

def pick_trades_to_test():
    with app.app_context():
        trades = get_active_trades()
        print("Available trades:")
        for trade in trades:
            print(f"ID: {trade['id']} - Ticker: {trade['ticker']} - Strike: {trade['short_strike']} - Side: {trade['side']} - Expiration: {trade['expiration_date']}")
    
        while True:
            try:
                input_ids = input("Enter the IDs of the trades you want to test (comma-separated) or 'all' for all trades: ").strip()
                if input_ids.lower() == 'all':
                    return trades
                ids = [int(id.strip()) for id in input_ids.split(',') if id.strip()]
                selected_trades = [trade for trade in trades if trade['id'] in ids]
                if selected_trades:
                    return selected_trades
                print("Invalid ID(s). Please try again.")
            except ValueError:
                print("Invalid input. Please enter numbers separated by commas or 'all'.")

@force_debug_log
def main():
    parser = argparse.ArgumentParser(description="Backtest watchlist trades")
    parser.add_argument("timeframe", help="Timeframe for backtest (e.g., 1y, 6m, 2w, 5d)")
    parser.add_argument("--list", action="store_true", help="List all active trade IDs")
    parser.add_argument("--pick", action="store_true", help="Pick trades to backtest interactively")
    parser.add_argument("--trade-ids", nargs='+', type=int, help="Backtest specific trade IDs")
    parser.add_argument("--random", action="store_true", help="Backtest a random trade")
    parser.add_argument("--all", action="store_true", help="Backtest all trades")
    parser.add_argument("--output", help="Output file for results (JSON)")
    args = parser.parse_args()

    with app.app_context():
        if args.list:
            list_active_trades()
            return

        if args.pick:
            trades_to_test = pick_trades_to_test()
        elif args.trade_ids:
            trades_to_test = [get_trade_by_id(id) for id in args.trade_ids]
        elif args.random:
            trades_to_test = [random.choice(get_active_trades())]
        elif args.all:
            trades_to_test = get_active_trades()
        else:
            print("Please specify an action: --list, --pick, --trade-ids, --random, or --all")
            return

        if not trades_to_test:
            print("No trades selected for backtesting.")
            return

        logger.info(f"Starting backtest for {len(trades_to_test)} trade(s) with timeframe: {args.timeframe}")
        logger.info(f"Backtest end date: {(date.today() - timedelta(days=1)).strftime('%Y-%m-%d')} (yesterday)")
        
        results = backtest_trades(trades_to_test, args.timeframe)
        
        if args.output:
            with open(args.output, 'w') as f:
                json.dump(results, f, indent=2)
            print(f"Results saved to {args.output}")
        else:
            print(json.dumps(results, indent=2))

if __name__ == "__main__":
    main()
