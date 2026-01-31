from scipy.stats import norm
import math
from datetime import datetime, timedelta
import re
from services.market_data import fetch_options_chain, fetch_next_earnings
from services.options_calculator import calculate_max_pain
import requests
import logging
import json
from config import Config
from utils.cache import LocalCache

local_cache = LocalCache()

# Add this at the top of the file, after the imports
def find_closest_strike(options, target):
    if not options:
        raise ValueError("No options provided to find closest strike")
    return min(options, key=lambda x: abs(float(x['Strike']) - float(target)))

def calculate_trade_metrics(calculated_metrics):
    ticker = calculated_metrics['ticker']
    logging.info(f"Starting calculate_trade_metrics for {ticker}")
    try:
        return {
            "ror": f"{round(calculated_metrics['ror'])}%",
            "pop": f"{round(calculated_metrics['pop'])}%",
            "ev": f"${calculated_metrics['ev']:.2f}" if calculated_metrics['ev'] >= 0 else f"-${abs(calculated_metrics['ev']):.2f}",
            "execution": f"${calculated_metrics['credit']:.2f}",
            "atm_iv": calculated_metrics['atm_iv'],
            "max_pain_strike": f"${calculated_metrics['max_pain_strike']:.1f}" if calculated_metrics['max_pain_strike'] is not None else "N/A",
            "composite_score": calculated_metrics['composite_score'],
            "days_to_er": calculated_metrics['days_to_er'],
            "next_earnings_date": calculated_metrics['next_earnings_date'],
            "earnings_time": calculated_metrics['earnings_time']
        }

    except Exception as e:
        logging.error(f"Error in calculate_trade_metrics for {ticker}: {str(e)}")
        raise

def determine_short_long_strikes(side_direction, strike_one, strike_two):
    logging.info(f"Determining short and long strikes for {side_direction}")
    strike_one = float(strike_one)
    strike_two = float(strike_two)
    
    # Extract the side from the combined side-direction string
    side = side_direction.split('-')[0].strip().lower()
    
    if side == 'call':
        # For call credit spreads, short the lower strike
        short_strike = min(strike_one, strike_two)
        long_strike = max(strike_one, strike_two)
    elif side == 'put':
        # For put credit spreads, short the higher strike
        short_strike = max(strike_one, strike_two)
        long_strike = min(strike_one, strike_two)
    else:
        raise ValueError("Invalid side. Must be 'Call - Bearish' or 'Put - Bullish'.")
    
    logging.info(f"Determined - Side: {side}, Short strike: {short_strike}, Long strike: {long_strike}")
    return short_strike, long_strike, side

def fetch_stock_price_for_typebot(ticker, use_cached=True):
    logging.info(f"Fetching stock price for {ticker} (use_cached={use_cached})")
    cache_key = f"typebot_stock_price_{ticker}"
    if use_cached:
        cached_data = local_cache.get(cache_key)
        if cached_data:
            logging.info(f"Returning cached stock price for {ticker}: {cached_data}")
            return cached_data

    url = f"{Config.STOCK_PRICE_URL}{ticker}/"
    headers = {
        'Authorization': f'Bearer {Config.API_KEY}',
        'accept': '*/*',
    }
    params = {
        'format': 'json',
        'token': Config.API_KEY
    }
    if use_cached:
        params['feed'] = 'cached'
    
    logging.info(f"Fetching stock price for {ticker} from URL: {url}")
    #logging.debug(f"Headers: {headers}")
    #logging.debug(f"Params: {params}")

    try:
        response = requests.get(url, headers=headers, params=params)
        logging.info(f"Response status code: {response.status_code}")
        
        if response.status_code == 204:
            logging.info("No cached data available, retrying without cache")
            del params['feed']
            response = requests.get(url, headers=headers, params=params)
            logging.info(f"New response status code: {response.status_code}")
        
        response.raise_for_status()
        data = response.json()
        logging.debug(f"Response data: {data}")
        
        price = float(data['last'][0])
        logging.info(f"Successfully fetched stock price for {ticker}: {price}")
        
        # Cache the result
        local_cache.set(cache_key, price)
        
        return price
    except requests.exceptions.HTTPError as e:
        if response.status_code == 400:
            logging.error(f"Bad request error for {ticker}: {response.text}")
        logging.error(f"HTTP error occurred while fetching stock price for {ticker}: {e}")
        return None
    except requests.exceptions.RequestException as e:
        logging.error(f"Error fetching stock price for {ticker}: {e}")
        return None
    except (KeyError, IndexError, ValueError) as e:
        logging.error(f"Error parsing stock price data for {ticker}: {e}")
        return None

def calculate_initial_trade_metrics(ticker, stock_price, side, short_strike, long_strike, expiration_date):
    logging.info(f"Calculating initial trade metrics for {ticker}")
    try:
        # Handle case where stock_price is empty or None
        if not stock_price:
            logging.info(f"Stock price not provided for {ticker}. Fetching current price.")
            stock_price = fetch_stock_price_for_typebot(ticker)
            if stock_price is None:
                raise ValueError(f"Unable to fetch stock price for {ticker}")
            logging.info(f"Fetched stock price for {ticker}: {stock_price}")
        
        # Convert inputs to appropriate types
        stock_price = float(str(stock_price).replace('$', ''))
        short_strike = float(str(short_strike).replace('$', ''))
        long_strike = float(str(long_strike).replace('$', ''))

        # Parse the side to get the option type and strategy
        if side.lower() == "call":
            option_type = 'call'
            is_bullish = False
            side = "Bearish - Call Credit Spread"
        elif side.lower() == "put":
            option_type = 'put'
            is_bullish = True
            side = "Bullish - Put Credit Spread"
        elif side == "short_call" or side == "Bearish - Call Credit Spread":
            option_type = 'call'
            is_bullish = False
        elif side == "short_put" or side == "Bullish - Put Credit Spread":
            option_type = 'put'
            is_bullish = True
        else:
            raise ValueError(f"Invalid side input: {side}")

        logging.info(f"Parsed side: option_type={option_type}, is_bullish={is_bullish}")

        # Calculate time to expiration
        today = datetime.today()
        if isinstance(expiration_date, str):
            try:
                # First, try to parse as "YYYY-MM-DD"
                expiration_date = datetime.strptime(expiration_date, "%Y-%m-%d")
            except ValueError:
                # If that fails, try the "Month. Day - 'Year" format
                expiration_date = expiration_date.replace('st', '').replace('nd', '').replace('rd', '').replace('th', '')
                expiration_date = datetime.strptime(expiration_date, "%b. %d - '%y")
        
        tte_days = (expiration_date - today).days
        tte = tte_days / 252 if tte_days > 0 else 1 / 252
        logging.info(f"Time to expiration: {tte_days} days, {tte:.4f} years")

        # Fetch options chain
        options_chain, _, _ = fetch_options_chain(ticker, expiration_date)
        if options_chain is None:
            raise ValueError(f"Unable to fetch options chain for {ticker}")

        #logging.info(f"Options chain keys: {options_chain.keys()}")
        logging.info(f"Number of options in chain: {len(options_chain['Symbol'])}")
        #logging.info(f"Sample option data: {dict(zip(options_chain.keys(), [options_chain[k][0] for k in options_chain.keys()]))}")

        # Create a list of option dictionaries
        all_options = [
            {key: options_chain[key][i] for key in options_chain.keys()}
            for i in range(len(options_chain['Symbol']))
        ]

        logging.info(f"Total number of options: {len(all_options)}")
        #logging.info(f"Sample option data: {all_options[0] if all_options else 'No options'}")

        # Filter options based on the option type
        side_options = [opt for opt in all_options if opt['Option Side'].lower() == option_type]
        logging.info(f"Number of {option_type} options: {len(side_options)}")
        #logging.info(f"Sample {option_type} option: {side_options[0] if side_options else 'No options'}")

        # Find the ATM option for IV
        atm_option = min(side_options, key=lambda x: abs(float(x['Strike']) - stock_price))
        #logging.info(f"ATM option: {atm_option}")
        
        if 'IV' not in atm_option:
            logging.error(f"IV key not found in ATM option for {ticker}")
            raise KeyError(f"IV key not found in ATM option for {ticker}")
        
        if atm_option['IV'] is None:
            logging.warning(f"ATM IV is None for {ticker}. Using a default value.")
            atm_iv = 0.3  # You can adjust this default value as needed
        else:
            try:
                atm_iv = float(atm_option['IV'])
            except ValueError:
                logging.error(f"Unable to convert IV to float for {ticker}. IV value: {atm_option['IV']}")
                raise

        # Handle case where atm_iv is 0 to avoid division by zero
        if atm_iv == 0:
            logging.warning(f"ATM IV is 0 for {ticker}. Using a small default value.")
            atm_iv = 0.01  # Small default value to avoid division by zero

        logging.info(f"ATM IV for {ticker}: {atm_iv:.4f}")

        # Find the closest strikes
        short_option = min(side_options, key=lambda x: abs(float(x['Strike']) - short_strike))
        long_option = min(side_options, key=lambda x: abs(float(x['Strike']) - long_strike))

        # Calculate all metrics
        credit = (float(short_option['Bid']) - float(long_option['Ask'])) * 100
        max_loss = (abs(float(short_option['Strike']) - float(long_option['Strike'])) - credit / 100) * 100
        ror = (credit / max_loss) * 100
        
        if option_type == 'call':
            pop = norm.cdf((short_strike - stock_price) / (atm_iv * stock_price * math.sqrt(tte)))
        else:
            pop = norm.cdf((stock_price - short_strike) / (atm_iv * stock_price * math.sqrt(tte)))
        pop_percentage = pop * 100
        
        ev = ((pop * credit) - ((1 - pop) * max_loss))/100
        
        max_pain_strike = calculate_max_pain(options_chain, options_chain, stock_price)
        
        # Calculate composite score
        composite_score = None
        try:
            if max_pain_strike is None or stock_price is None:
                raise ValueError("Max pain strike or stock price is None")

            dist_to_max_pain = (stock_price - max_pain_strike) / max_pain_strike * 100
            dist_of_short_strike_to_max_pain = (short_strike - max_pain_strike) / max_pain_strike * 100

            if option_type == 'call':
                risk_factor = dist_to_max_pain - dist_of_short_strike_to_max_pain
                composite_score = -risk_factor 
            else:
                risk_factor = dist_of_short_strike_to_max_pain - dist_to_max_pain
                composite_score = -risk_factor

            composite_score = round(composite_score, 1) 
        except Exception as e:
            logging.error(f"Error calculating composite score: {e}")

        # Fetch earnings data
        next_earnings_date, earnings_time, days_to_er = fetch_next_earnings(ticker)

        calculated_metrics = {
            "ticker": ticker,
            "stock_price": stock_price,
            "side": side,
            "short_strike": short_strike,
            "long_strike": long_strike,
            "expiration_date": expiration_date.strftime('%Y-%m-%d'),
            "tte": tte,
            "tte_days": tte_days,
            "option_type": option_type,
            "is_bullish": is_bullish,
            "credit": credit,
            "max_loss": max_loss,
            "ror": ror,
            "pop": pop_percentage,
            "ev": ev,
            "atm_iv": atm_iv,
            "max_pain_strike": max_pain_strike,
            "composite_score": composite_score,
            "next_earnings_date": next_earnings_date,
            "earnings_time": earnings_time,
            "days_to_er": days_to_er,
        }

        # Format the values for display
        formatted_metrics = {
            "pop": f"{pop_percentage:.1f}%",
            "ror": f"{ror:.1f}%",
            "ev": f"${ev:.2f}" if ev >= 0 else f"-${abs(ev):.2f}",
            "min_credit": f"${round(credit)}",
            "max_loss": f"${max_loss:.1f}",
            "iv": f"{round(atm_iv * 100)}%",
            "max_pain": f"${max_pain_strike:.1f}",
            "stock_price": f"${stock_price:.2f}",
            "short_strike": f"${short_strike:.1f}",
            "long_strike": f"${long_strike:.1f}",
            "days_to_expiration": tte_days,
            "composite_score": composite_score
        }

        return calculated_metrics, formatted_metrics

    except Exception as e:
        logging.error(f"Error in calculate_initial_trade_metrics for {ticker}: {str(e)}", exc_info=True)
        raise