import requests
from datetime import datetime, timezone, timedelta, time as datetime_time
from config import Config
from utils.cache import LocalCache, local_cache
from utils.market_utils import is_market_open
import json
import time
import pandas as pd
import logging
import random
from functools import wraps, lru_cache
import sqlite3
import pytz
import yfinance as yf
from finvizfinance.quote import finvizfinance
from requests.adapters import HTTPAdapter
from requests.packages.urllib3.util.retry import Retry

local_cache = LocalCache()

def create_retry_session(retries=3, backoff_factor=0.3, status_forcelist=(500, 502, 504)):
    session = requests.Session()
    retry = Retry(
        total=retries,
        read=retries,
        connect=retries,
        backoff_factor=backoff_factor,
        status_forcelist=status_forcelist,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount('http://', adapter)
    session.mount('https://', adapter)
    return session

def retry_with_exponential_backoff(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        max_tries = 5
        retry_delay = 1
        for attempt in range(max_tries):
            try:
                return func(*args, **kwargs)
            except requests.exceptions.RequestException as e:
                if attempt == max_tries - 1:
                    logging.error(f"Max retries reached. Error: {str(e)}")
                    return None, None
                wait_time = retry_delay * (2 ** attempt) + random.uniform(0, 1)
                logging.warning(f"Request failed. Retrying in {wait_time:.2f} seconds...")
                time.sleep(wait_time)
    return wrapper

def cached(cache_obj, expiration_time=timedelta(hours=24)):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            cache_key = f"{func.__name__}:{args}:{kwargs}"
            try:
                cached_result = cache_obj.get(cache_key)
                if cached_result is not None:
                    return cached_result
                result = func(*args, **kwargs)
                cache_obj.set(cache_key, result, expiration=expiration_time)
                return result
            except Exception as e:
                logging.error(f"Error in cache operation for {func.__name__}: {e}")
                return func(*args, **kwargs)
        return wrapper
    return decorator

def cache_for_30_minutes(func):
    cache = {}
    @wraps(func)
    def wrapper(ticker, use_cached=True):
        current_time = datetime.now()
        if use_cached and ticker in cache:
            cached_result, timestamp = cache[ticker]
            if current_time - timestamp < timedelta(minutes=30):
                return cached_result
        
        result = func(ticker, use_cached)
        cache[ticker] = (result, current_time)
        return result
    return wrapper

def retry_with_backoff(retries=3, backoff_in_seconds=1):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            x = 0
            while True:
                try:
                    return func(*args, **kwargs)
                except (requests.exceptions.RequestException, ValueError) as e:
                    if x == retries:
                        raise
                    else:
                        sleep = backoff_in_seconds * 2 ** x + random.uniform(0, 1)
                        logging.warning(f"Retrying {func.__name__} in {sleep:.2f} seconds due to {str(e)}")
                        time.sleep(sleep)
                        x += 1
        return wrapper
    return decorator

@retry_with_backoff()
def fetch_options_chain(ticker, expiration_date, use_cached=True):
    # Ensure expiration_date is in the correct format (YYYY-MM-DD)
    if isinstance(expiration_date, datetime):
        expiration_date = expiration_date.strftime('%Y-%m-%d')
    elif isinstance(expiration_date, str):
        try:
            datetime.strptime(expiration_date, '%Y-%m-%d')
        except ValueError:
            raise ValueError("Incorrect expiration date format, should be YYYY-MM-DD")

    cache_key = f"{ticker}_{expiration_date}"

    # Check if we should use cached data
    if use_cached:
        cached_data = local_cache.get(cache_key)
        if cached_data:
            return cached_data

    headers = {
        'Authorization': f'Bearer {Config.API_KEY}',
        'accept': '*/*',
    }
    
    url = f"{Config.OPTIONS_URL}{ticker}/?format=json&expiration={expiration_date}&human=true&token={Config.API_KEY}"
    
    if use_cached:
        url += "&feed=cached"
    
    logging.info(f"Fetching options chain from URL: {url}")
    
    try:
        response = requests.get(url, headers=headers)
        logging.info(f"Options chain API response status: {response.status_code}")
        #logging.info(f"Response headers: {response.headers}")
        
        if response.status_code == 404:
            logging.error(f"404 Error. Response content: {response.text}")
        
        if response.status_code == 204:  # No Content
            logging.info("No cached data available, retrying without cache")
            # Retry without cache
            url = url.replace("&feed=cached", "")
            logging.info(f"Retrying with URL: {url}")
            response = requests.get(url, headers=headers)
            logging.info(f"Retry response status: {response.status_code}")
        
        if response.status_code in [200, 203]:  # Accept both 200 and 203 status codes
            data = response.json()
            logging.info(f"Successfully fetched options chain data for {ticker}")
            #logging.debug(f"Options chain data: {json.dumps(data, indent=2)}")  # Pretty print the entire data

            if isinstance(data, dict) and ('Symbol' in data or all(key in data for key in ['Symbol', 'Underlying', 'Expiration Date', 'Option Side', 'Strike'])):
                #logging.info(f"Options chain structure seems correct. Keys: {data.keys()}")
                logging.info(f"Number of options: {len(data['Symbol']) if 'Symbol' in data else 'Unknown'}")
                # Convert headers to a regular dictionary
                headers_dict = dict(response.headers)
                
                # Cache the data regardless of market status
                try:
                    local_cache.set(cache_key, (data, headers_dict, "api"))
                except Exception as e:
                    logging.error(f"Error setting cache for {cache_key}: {e}")
                return data, headers_dict, "api"
            else:
                logging.error(f"Unexpected data format for {ticker}. Data keys: {data.keys() if isinstance(data, dict) else 'Not a dict'}")
                return None, None, "unexpected_format"
        else:
            logging.error(f"Error fetching data for {ticker}. Status code: {response.status_code}")
            logging.error(f"Response content: {response.text}")
            return None, None, f"error_{response.status_code}"
    
    except requests.exceptions.RequestException as e:
        logging.error(f"Request exception in fetch_options_chain for {ticker}: {e}")
        return None, None, "error"
    except Exception as e:
        logging.error(f"Unexpected error in fetch_options_chain for {ticker}: {e}")
        return None, None, "error"

@retry_with_backoff()
def fetch_strike_prices(ticker, expiration_date, side, use_cached=True):
    logging.info(f"Fetching strike prices for {ticker}, expiration: {expiration_date}, side: {side}")
    options_chain, headers, source = fetch_options_chain(ticker, expiration_date, use_cached)
    
    if options_chain is None:
        logging.error(f"Failed to fetch options chain for {ticker}")
        return None, None, "error"

    try:
        if isinstance(options_chain, dict):
            if 'data' in options_chain:
                options_data = options_chain['data']
            else:
                options_data = [options_chain]
        elif isinstance(options_chain, list):
            options_data = options_chain
        else:
            logging.error(f"Unexpected options chain format for {ticker}: {type(options_chain)}")
            return None, None, "unexpected_format"

        logging.info(f"Options data type: {type(options_data)}, length: {len(options_data) if isinstance(options_data, list) else 'N/A'}")
        
        # Log the structure of the first option (if available)
        #if options_data and isinstance(options_data, list) and len(options_data) > 0:
            #logging.info(f"Sample option data: {options_data[0]}")

        # Extract just 'Call' or 'Put' from the side input and convert to lowercase
        side = side.split(' - ')[0].lower()
        logging.info(f"Filtered side for option type: {side}")

        def match_option_side(option_side, target_side):
            if isinstance(option_side, list):
                return any(s.lower() == target_side for s in option_side if isinstance(s, str))
            elif isinstance(option_side, str):
                return option_side.lower() == target_side
            else:
                return False

        relevant_options = [opt for opt in options_data if match_option_side(opt.get('Option Side', ''), side)]
        logging.info(f"Relevant options: {len(relevant_options)}")

        # Log a sample of relevant options (if any)
        if relevant_options:
            logging.info(f"Sample relevant option: {relevant_options[0]}")

        def extract_strike(strike):
            if isinstance(strike, list):
                return [float(s) for s in strike if isinstance(s, (int, float, str))]
            elif isinstance(strike, (int, float, str)):
                return [float(strike)]
            else:
                return []

        strikes = sorted(set(strike for opt in relevant_options for strike in extract_strike(opt.get('Strike', []))))
        logging.info(f"Extracted strikes: {strikes}")
        
        return strikes, headers, source
    except Exception as e:
        logging.error(f"Error processing options data for {ticker}: {e}", exc_info=True)
        return None, None, "error"

def fetch_next_earnings(ticker):
    db_path = Config.EARNINGS_DB_PATH
    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    try:
        current_time = datetime.now(timezone.utc)
        one_week_ago = (current_time - timedelta(days=7)).strftime('%Y-%m-%d')
        
        # First, check for the most recent earnings within the past week
        cursor.execute('''
            SELECT earnings_date, report_time
            FROM earnings
            WHERE ticker = ? AND earnings_date BETWEEN ? AND ?
            ORDER BY earnings_date DESC LIMIT 1
        ''', (ticker, one_week_ago, current_time.strftime('%Y-%m-%d')))
        result = cursor.fetchone()
        
        if not result:
            # If no recent earnings, get the next future earnings date
            cursor.execute('''
                SELECT earnings_date, report_time
                FROM earnings
                WHERE ticker = ? AND earnings_date > ?
                ORDER BY earnings_date ASC LIMIT 1
            ''', (ticker, current_time.strftime('%Y-%m-%d')))
            result = cursor.fetchone()
        
        print(f"Debug: fetch_next_earnings for {ticker} returned: {result}")
        
        if result:
            next_er_date_str, next_er_time = result
            if next_er_date_str:
                next_er_date = datetime.strptime(next_er_date_str, '%Y-%m-%d').replace(tzinfo=timezone.utc)
                
                # Calculate the exact earnings report time
                if next_er_time == 'before open':
                    er_time = datetime.combine(next_er_date.date(), datetime_time(9, 30))  # 9:30 AM ET
                elif next_er_time == 'after close':
                    er_time = datetime.combine(next_er_date.date(), datetime_time(16, 0))  # 4:00 PM ET
                else:
                    er_time = datetime.combine(next_er_date.date(), datetime_time(12, 0))  # Default to noon if time is unclear
                
                er_time = er_time.replace(tzinfo=pytz.timezone('US/Eastern'))
                time_until_er = er_time - current_time.astimezone(pytz.timezone('US/Eastern'))
                hours_until_er = time_until_er.total_seconds() / 3600
                
                if hours_until_er > 0:
                    return next_er_date_str, next_er_time, f"{hours_until_er:.1f} Hrs"
                else:
                    return next_er_date_str, next_er_time, "Recent"
            else:
                logging.info(f"No valid earnings date found for {ticker}")
                return None, None, None
        else:
            logging.info(f"No earnings data found for {ticker}")
            return None, None, None
    except Exception as e:
        logging.error(f"Error fetching earnings data for {ticker} from database: {e}")
        return None, None, None
    finally:
        conn.close()

def batch_fetch_stock_prices(tickers):
    stock_data = {}
    headers = None
    for ticker in tickers:
        url = f"{Config.STOCK_PRICE_URL}{ticker}/"
        headers = {
            'Authorization': f'Bearer {Config.API_KEY}',
            'accept': '*/*',
        }
        params = {
            'format': 'json',
            'token': Config.API_KEY,
            'feed': 'cached'
        }
        try:
            response = requests.get(url, headers=headers, params=params)
            if response.status_code == 204:
                # No cached data, retry without cache
                del params['feed']
                response = requests.get(url, headers=headers, params=params)
            response.raise_for_status()
            data = response.json()
            last_price = data['last'][0]
            bid = data['bid'][0]
            ask = data['ask'][0]
            mid = (float(bid) + float(ask)) / 2
            stock_data[ticker] = {'price': last_price, 'mid': mid}
        except requests.exceptions.RequestException as e:
            import logging
            logging.error(f"Error fetching stock price for {ticker}: {e}")
            stock_data[ticker] = None
    return stock_data, headers

@retry_with_backoff()
def fetch_stock_price(tickers, use_cached=False):
    if isinstance(tickers, str):
        tickers = [tickers]
    
    logging.info(f"Fetching latest stock prices for {', '.join(tickers)}")

    prices = {}
    headers_dict = {}

    session = create_retry_session()

    for ticker in tickers:
        url = f"{Config.STOCK_PRICE_URL}{ticker}/"
        headers = {
            'Authorization': f'Bearer {Config.API_KEY}',
            'accept': '*/*',
        }
        params = {
            'format': 'json',
            'token': Config.API_KEY
        }

        try:
            logging.info(f"Sending request to {url}")
            response = session.get(url, headers=headers, params=params, timeout=10)
            logging.info(f"Received response with status code {response.status_code} for {ticker}")
            
            response.raise_for_status()
            data = response.json()
            logging.info(f"Successfully parsed JSON response for {ticker}")
            
            if 'last' in data and data['last']:
                price = float(data['last'][0])
                logging.info(f"Extracted latest price for {ticker}: {price}")
                prices[ticker] = price
                
                # Store headers for the last successful request
                headers_dict = dict(response.headers)
            else:
                logging.error(f"Missing or invalid 'last' price in response for {ticker}")
                prices[ticker] = None

        except requests.exceptions.RequestException as e:
            logging.error(f"Request exception in fetch_stock_price for {ticker}: {str(e)}")
            prices[ticker] = None
        except ValueError as e:
            logging.error(f"JSON parsing error in fetch_stock_price for {ticker}: {str(e)}")
            prices[ticker] = None
        except Exception as e:
            logging.error(f"Unexpected error in fetch_stock_price for {ticker}: {str(e)}")
            prices[ticker] = None

    if len(tickers) == 1:
        return prices[tickers[0]], headers_dict
    else:
        return prices, headers_dict



@retry_with_backoff()
@cached(local_cache, expiration_time=timedelta(days=30))  # Cache for 1 day
def fetch_expiration_dates(ticker):
    url = f"https://api.marketdata.app/v1/options/expirations/{ticker}/?format=json&human=true&token={Config.API_KEY}"
    headers = {
        'Authorization': f'Bearer {Config.API_KEY}',
        'accept': '*/*',
    }
    
    try:
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()
        
        if 'Expirations' in data:
            return data['Expirations']
        else:
            logging.error(f"Unexpected response format for {ticker} expirations: {data}")
            return []
    except requests.exceptions.RequestException as e:
        logging.error(f"Error fetching expiration dates for {ticker}: {e}")
        return []
    except ValueError as e:
        logging.error(f"Error parsing JSON for {ticker}: {e}")
        return []
    except Exception as e:
        logging.error(f"Unexpected error fetching expiration dates for {ticker}: {e}")
        return []

@retry_with_backoff()
@cached(local_cache, expiration_time=timedelta(days=1))  # Cache for 1 day
def fetch_news_data(ticker, days=7):
    end_date = datetime.now()
    start_date = end_date - timedelta(days=days)
    url = f"https://api.marketdata.app/v1/stocks/news/{ticker}/"
    params = {
        "format": "json",
        "from": start_date.strftime("%Y-%m-%d"),
        "human": "true",
        "token": Config.API_KEY
    }
    try:
        response = requests.get(url, params=params)
        response.raise_for_status()
        data = response.json()
        logging.info(f"Successfully fetched news data for {ticker}")
        return data
    except requests.RequestException as e:
        logging.error(f"Error fetching news data for {ticker}: {str(e)}")
        return None
    except ValueError as e:
        logging.error(f"Error parsing JSON for {ticker}: {str(e)}")
        return None

@retry_with_backoff()
@cached(local_cache, expiration_time=timedelta(days=1))
def fetch_historical_data(ticker, period="1mo"):
    try:
        stock = yf.Ticker(ticker)
        hist = stock.history(period=period)
        
        # Convert DataFrame to a dictionary with serializable types
        hist_dict = {
            'Open': hist['Open'].to_dict(),
            'High': hist['High'].to_dict(),
            'Low': hist['Low'].to_dict(),
            'Close': hist['Close'].to_dict(),
            'Volume': hist['Volume'].to_dict()
        }
        
        # Convert Timestamp keys to string
        for key in hist_dict:
            hist_dict[key] = {k.strftime('%Y-%m-%d'): v for k, v in hist_dict[key].items()}
        
        return hist_dict
    except Exception as e:
        logging.error(f"Error fetching historical data for {ticker}: {str(e)}")
        return None

@retry_with_backoff()
@cached(local_cache, expiration_time=timedelta(hours=24))
def fetch_market_cap(ticker):
    try:
        stock = yf.Ticker(ticker)
        return stock.info.get('marketCap')
    except Exception as e:
        logging.error(f"Error fetching market cap for {ticker}: {str(e)}")
        return None

@retry_with_backoff()
@cached(local_cache, expiration_time=timedelta(days=7))
def fetch_beta(ticker):
    try:
        stock = yf.Ticker(ticker)
        return stock.info.get('beta')
    except Exception as e:
        logging.error(f"Error fetching beta for {ticker}: {str(e)}")
        return None

@lru_cache(maxsize=None)
def fetch_stock_info(ticker):
    try:
        stock = yf.Ticker(ticker)
        
        # Log raw info
        logging.debug(f"Raw info for {ticker}: {stock.info}")
        
        info = stock.info

        # Initialize with default values
        stock_info = {
            'market_cap': None,
            'beta': None,
            'institutional_ownership': None,
            'average_volume': None
        }

        # Update with available information
        if 'marketCap' in info:
            stock_info['market_cap'] = info['marketCap']
        if 'beta' in info:
            stock_info['beta'] = info['beta']
        if 'averageVolume' in info:
            stock_info['average_volume'] = info['averageVolume']

        # Fetch institutional holders data and check columns
        try:
            institutional_holders = stock.institutional_holders
            logging.debug(f"Raw institutional holders for {ticker}: {institutional_holders}")
        except Exception as e:
            logging.error(f"Error fetching institutional holders for {ticker}: {str(e)}")
            institutional_holders = None

        if institutional_holders is not None:
            columns = institutional_holders.columns if not institutional_holders.empty else []
            logging.info(f"Institutional holders columns for {ticker}: {columns}")
        else:
            columns = []

        # Extract institutional ownership
        if institutional_holders is not None and not institutional_holders.empty:
            if '% Out' in columns:
                total_shares = info.get('sharesOutstanding', 0)
                if total_shares > 0:
                    stock_info['institutional_ownership'] = institutional_holders['% Out'].sum() / 100
            elif 'Shares' in columns:
                stock_info['institutional_ownership'] = institutional_holders['Shares'].sum() / info.get('sharesOutstanding', 1)
            else:
                logging.warning(f"'% Out' or 'Shares' column not found in institutional holders data for {ticker}")
                stock_info['institutional_ownership'] = info.get('institutionPercent') or info.get('institutionsPercentHeld')
        else:
            stock_info['institutional_ownership'] = info.get('institutionPercent') or info.get('institutionsPercentHeld')

        # If institutional ownership is still None, try fetching from Finviz
        if stock_info['institutional_ownership'] is None:
            try:
                finviz_stock = finvizfinance(ticker)
                stock_fundament = finviz_stock.ticker_fundament()
                logging.debug(f"Finviz data for {ticker}: {stock_fundament}")
                inst_own = stock_fundament.get('Inst Own')
                if inst_own:
                    stock_info['institutional_ownership'] = float(inst_own.strip('%')) / 100
            except Exception as e:
                logging.warning(f"Error fetching institutional ownership from Finviz for {ticker}: {str(e)}")

        logging.info(f"Final stock info for {ticker}: {stock_info}")
        return {k: v for k, v in stock_info.items() if v is not None}

    except Exception as e:
        logging.error(f"Error fetching stock info for {ticker}: {str(e)}", exc_info=True)
        return {}