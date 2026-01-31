from flask import Blueprint, render_template, request, session, g, jsonify, flash, current_app, Response
from datetime import datetime, timedelta, date
from services.market_data import fetch_stock_price, fetch_options_chain
from services.options_calculator import calculate_implied_volatility, calculate_ror_for_column, calculate_max_pain 
from services.watchlist_service import get_watchlist_count, add_to_watchlist, update_csv_file, log_incomplete_data
from utils.market_utils import is_market_open, get_market_status_and_time, update_api_usage, get_api_usage
from services.earnings_data import get_tickers_with_upcoming_earnings, get_tickers_with_upcoming_earnings_for_period
from utils.string_utils import price_to_float
from scipy.stats import norm
import sqlite3
import math
import os
import pytz
from datetime import datetime, time as datetime_time
import re
import json
from config import Config
from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
from pushbullet import Pushbullet
from pushbullet.errors import PushbulletError
from requests.exceptions import RequestException
import threading
from routes.watchlist import set_update_flag
from utils.common import update_common_data, set_fetch_flag, clear_fetch_flag, is_fetch_in_progress
from services.proxy_service import proxies
from utils.debug import debug_output
from services.safety_score import get_safety_score_debug

research_bp = Blueprint('research', __name__)
incomplete_data_tickers = []
DB_NAME = Config.EARNINGS_DB_PATH


logging.getLogger("pushbullet").setLevel(logging.WARNING)

def parse_float_or_none(value):
    if value.lower() == 'off':
        return None
    try:
        return float(value)
    except ValueError:
        return None

def parse_float_or_off(value):
    if value.lower() == 'off':
        return 'off'
    try:
        return float(value)
    except ValueError:
        return 'off'

@research_bp.route('/add_all_results', methods=['POST'])
def add_all_results():
    all_options_data = session.get('scanner_results', [])
    added_count = 0
    for item in all_options_data:
        result, message = add_to_watchlist(item)
        if result:
            added_count += 1
    
    return jsonify({
        "status": "success",
        "added_count": added_count,
        "watchlist_count": get_watchlist_count()
    })

@research_bp.route('/research', methods=['GET', 'POST'])
def research():
    common_data = update_common_data() 
    global incomplete_data_tickers
    print(f"Request method: {request.method}")
    print(f"Form data: {request.form}")

    default_filters = {
        'expiration_date': (datetime.today() + timedelta(days=(4 - datetime.today().weekday() + 7) % 7)).strftime('%Y-%m-%d'),
        'option_type': 'both',
        'min_pop': '90',  # Changed from '85' to '90'
        'max_pop': 'off',
        'min_ror': '3',
        'max_ror': '50',
        'min_ev': '-0.05',  # Changed from '0' to '-0.05'
        'min_score': '8',  # Changed from '10' to '7'
        'auto_fetch_interval': 'off',  # Changed from 'off' to '1800' (30 minutes in seconds)
    }

    filters = session.get('research_filters', default_filters)
    tickers = session.get('research_tickers', '')

    all_options_data = [] 
    total_trades_considered = 0 

    if request.method == 'POST':
        filters = {
            'expiration_date': request.form.get('expiration_date', default_filters['expiration_date']),
            'option_type': request.form.get('option_type', default_filters['option_type']),
            'min_pop': request.form.get('min_pop', default_filters['min_pop']),
            'max_pop': request.form.get('max_pop', default_filters['max_pop']),
            'min_ror': request.form.get('min_ror', default_filters['min_ror']),
            'max_ror': request.form.get('max_ror', default_filters['max_ror']),
            'min_ev': request.form.get('min_ev', default_filters['min_ev']),
            'min_score': request.form.get('min_score', default_filters['min_score']),
            'auto_fetch_interval': request.form.get('auto_fetch_interval', default_filters['auto_fetch_interval']),
        }
        tickers = request.form.get('tickers', '')
        session['research_filters'] = filters
        session['research_tickers'] = tickers
        session['auto_fetch_interval'] = filters['auto_fetch_interval']

        tickers_list = [ticker.strip().upper() for ticker in re.split(r'[,\s]+', tickers) if ticker.strip()]
        expiration_date = filters['expiration_date']
        option_type = filters['option_type']
        min_pop = parse_float_or_none(filters['min_pop'])
        max_pop = parse_float_or_none(filters['max_pop'])
        min_ror = parse_float_or_none(filters['min_ror'])
        max_ror = parse_float_or_none(filters['max_ror'])
        min_ev = parse_float_or_off(filters['min_ev'])
        min_score = parse_float_or_off(filters['min_score'])
        
        if 'clear_tickers' in request.form:
            session.pop('research_tickers', None)
            tickers = ''
        else:
            tickers = request.form.get('tickers', '')
            session['research_tickers'] = tickers

        if 'fetch_and_add_all' in request.form:
            if is_fetch_in_progress():
                flash("A fetch operation is already in progress. Please wait for it to complete.", "warning")
                return jsonify({"status": "error", "message": "Fetch already in progress"}), 409

            set_fetch_flag()
            try:
                is_auto_fetch = request.form.get('is_auto_fetch') == 'true'
                
                all_options_data, total_trades_considered = fetch_all_options_data(tickers_list, expiration_date, option_type, min_pop, max_pop, min_ror, max_ror, min_ev, min_score)
                initial_watchlist_count = get_watchlist_count()
                add_all_to_watchlist(all_options_data)
                final_watchlist_count = get_watchlist_count()
                added_count = final_watchlist_count - initial_watchlist_count
                
                if is_auto_fetch:
                    os.environ['AUTO_FETCH'] = 'TRUE'
                
                if incomplete_data_tickers:
                    flash(f"Incomplete options data for: {', '.join(incomplete_data_tickers)}. Some calculations may be affected.", "warning")
                
                response_data = {
                    "status": "success",
                    "added_count": added_count,
                    "watchlist_count": final_watchlist_count,
                    "incomplete_data": len(incomplete_data_tickers) > 0,
                    "options_data": [item.to_dict() if hasattr(item, 'to_dict') else item for item in all_options_data],
                    "total_trades_considered": total_trades_considered
                }
                
                if is_auto_fetch:
                    response_data["is_auto_fetch"] = True
                
                clear_fetch_flag()
                return jsonify(response_data)
            except Exception as e:
                clear_fetch_flag()
                logging.error(f"Error in fetch_and_add_all: {str(e)}")
                return jsonify({"status": "error", "message": str(e)}), 500
            finally:
                clear_fetch_flag()

        elif 'fetch_data' in request.form:
            all_options_data, total_trades_considered = fetch_all_options_data(tickers_list, expiration_date, option_type, min_pop, max_pop, min_ror, max_ror, min_ev, min_score)
            session['scanner_results'] = all_options_data
            session['total_trades_considered'] = total_trades_considered
            if incomplete_data_tickers:
                flash(f"Incomplete options data for: {', '.join(incomplete_data_tickers)}. Some calculations may be affected.", "warning")
    
    else:
        filters['auto_fetch_interval'] = session.get('auto_fetch_interval', default_filters['auto_fetch_interval'])
        all_options_data = session.get('scanner_results', [])
        total_trades_considered = session.get('total_trades_considered', 0)

    try:
        watchlist_count = get_watchlist_count()
    except Exception as e:
        import logging
        logging.error(f"Error getting watchlist count: {e}")
        watchlist_count = 0

    common_data = update_common_data()
    today = datetime.today()
    days_until_friday = (4 - today.weekday() + 7) % 7
    days_until_friday = days_until_friday if days_until_friday != 0 else 7
    default_expiration_date = (today + timedelta(days=days_until_friday)).strftime('%Y-%m-%d')
    expiration_date = filters.get('expiration_date', default_expiration_date)
    min_pop = filters.get('min_pop', '85')
    max_pop = filters.get('max_pop', 'off')
    min_ror = filters.get('min_ror', '3')
    max_ror = filters.get('max_ror', 'off')
    min_ev = filters.get('min_ev', '0')
    min_score = filters.get('min_score', '10')
    min_pop = parse_float_or_none(min_pop)
    max_pop = parse_float_or_none(max_pop)
    min_ror = parse_float_or_none(min_ror)
    max_ror = parse_float_or_none(max_ror)
    min_ev = parse_float_or_off(min_ev)
    min_score = parse_float_or_off(min_score)
    option_type = filters.get('option_type', 'both')
    tickers_list = [ticker.strip().upper() for ticker in tickers.split(',') if ticker.strip()]

    def ev_to_float(ev_string):
        try:
            return float(ev_string.replace('$', '').replace(',', ''))
        except ValueError:
            return float('-inf')  # Return negative infinity for 'N/A' or invalid values

    return render_template('research.html', 
                           filters=filters,
                           tickers=tickers,
                           options_data=all_options_data,
                           expiration_date=expiration_date,
                           current_date=today,
                           timedelta=timedelta,
                           min_pop=min_pop,
                           max_pop=max_pop,
                           min_ror=min_ror,
                           max_ror=max_ror,
                           incomplete_data_tickers=incomplete_data_tickers,
                           min_ev=min_ev,
                           min_score=min_score,
                           watchlist_count=watchlist_count,
                           option_type=option_type,
                           trade_count=len(all_options_data),
                           total_trades_considered=total_trades_considered,
                           auto_fetch_interval=filters.get('auto_fetch_interval', 'off'), 
                           token_estimate=len(tickers_list) * 3 if tickers_list else 0,
                           **common_data)


@research_bp.route('/clear_scanner_results', methods=['POST'])
def clear_scanner_results():
    if 'scanner_results' in session:
        del session['scanner_results']
    return jsonify({"status": "success"})
    
def fetch_all_options_data(tickers, expiration_date, option_type, min_pop, max_pop, min_ror, max_ror, min_ev, min_score):
    global incomplete_data_tickers
    incomplete_data_tickers = []  # Reset the list at the start of each fetch
    all_options_data = []
    total_trades_considered = 0
    today = datetime.today()
    min_ev = None if min_ev == 'off' else float(min_ev)
    min_score = None if min_score == 'off' else float(min_score)

    semaphore = threading.Semaphore(40)

    def fetch_data_with_semaphore(ticker):
        with semaphore:
            return fetch_data(ticker)

    def calculate_composite_score(stock_price, short_strike, max_pain_strike, side, transformed_safety_score):
        if max_pain_strike is None or stock_price is None or transformed_safety_score is None:
            return None
        dist_to_max_pain = (stock_price - max_pain_strike) / max_pain_strike * 100
        dist_of_short_strike_to_max_pain = (short_strike - max_pain_strike) / max_pain_strike * 100
        
        if side.lower() == 'call':
            risk_factor = dist_to_max_pain - dist_of_short_strike_to_max_pain
        elif side.lower() == 'put':
            risk_factor = dist_of_short_strike_to_max_pain - dist_to_max_pain
        else:
            return None
        
        composite_score = -risk_factor
        final_score = composite_score * transformed_safety_score
        return final_score

    def fetch_data(ticker):
        # Check if market is open
        est = pytz.timezone('US/Eastern')
        now = datetime.now(est)
        market_open = datetime_time(9, 30)
        market_close = datetime_time(16, 0)
        is_market_hours = market_open <= now.time() <= market_close and now.weekday() < 5

        # Use fresh data during market hours, otherwise allow cached data
        stock_price, stock_headers = fetch_stock_price(ticker, use_cached=not is_market_hours)

        options_result = fetch_options_chain(ticker, expiration_date, use_cached=True)
        
        if options_result and len(options_result) >= 2:
            options_chain, options_headers = options_result[:2]
        else:
            options_chain, options_headers = None, None
        
        # Fetch the transformed safety score
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        c.execute("SELECT transformed_score FROM company_safety_scores WHERE ticker = ?", (ticker,))
        result = c.fetchone()
        transformed_safety_score = result[0] if result else None
        conn.close()
        
        if options_chain and isinstance(options_chain, dict):
            calls_present = any(side.lower() == 'call' for side in options_chain.get('Option Side', []))
            puts_present = any(side.lower() == 'put' for side in options_chain.get('Option Side', []))
            
            if not (calls_present and puts_present):
                incomplete_data_tickers.append(ticker)
                logging.warning(f"Incomplete options data for {ticker}. Calls present: {calls_present}, Puts present: {puts_present}")
        else:
            incomplete_data_tickers.append(ticker)
            logging.warning(f"No options data available for {ticker}")
        
        return ticker, stock_price, stock_headers, options_chain, options_headers, transformed_safety_score

    with ThreadPoolExecutor(max_workers=39) as executor:
        futures = [executor.submit(fetch_data_with_semaphore, ticker) for ticker in tickers]
        for future in as_completed(futures):
            ticker, stock_price, stock_headers, options_chain, options_headers, transformed_safety_score = future.result()
            
            headers = stock_headers or options_headers
            #update_api_usage(headers)
            
            if ticker in incomplete_data_tickers:
                logging.info(f"Skipping {ticker} due to incomplete options data")
                continue
            
            if stock_price and options_chain:
                logging.info(f"Processing {ticker} with stock price: {stock_price}")
                
                try:
                    options_list = [
                        {key: options_chain[key][i] for key in options_chain.keys()}
                        for i in range(len(options_chain['Symbol']))
                    ]

                    calls_chain = [option for option in options_list if option['Option Side'].lower() == 'call']
                    puts_chain = [option for option in options_list if option['Option Side'].lower() == 'put']

                    all_options = calls_chain + puts_chain
                    
                    if not all_options:
                        logging.warning(f"No options data available for {ticker}")
                        continue

                    atm_option = min(all_options, key=lambda x: abs(float(x['Strike']) - stock_price))
                    atm_strike = float(atm_option['Strike'])
                    
                    if 'IV' not in atm_option or atm_option['IV'] is None:
                        logging.warning(f"No valid IV found for {ticker}, skipping")
                        continue

                    atm_iv = float(atm_option['IV'])

                    if atm_iv <= 0:
                        logging.warning(f"Invalid IV ({atm_iv}) for {ticker}, skipping")
                        continue

                    tte_days = (datetime.strptime(expiration_date, '%Y-%m-%d') - today).days
                    tte = tte_days / 252 if tte_days > 0 else 1 / 252

                    best_options = {}  # New dictionary to store the best option for each short strike

                    if option_type in ['call','calls','both']:
                        sorted_calls = sorted(calls_chain, key=lambda x: float(x['Strike']), reverse=True)
                        
                        for i in range(len(sorted_calls)):
                            call = sorted_calls[i]
                            call_strike = float(call['Strike'])
                            
                            if call_strike >= stock_price:
                                for j in range(1, min(11, i + 1)):
                                    long_call = sorted_calls[i-j]
                                    long_call_strike = float(long_call['Strike'])
                                    current_price = float(call['Bid'])
                                    next_price = float(long_call['Ask'])
                                    ror_value = calculate_ror_for_column(current_price, next_price, call_strike, long_call_strike, stock_price, is_call=True)
                                    total_trades_considered += 1
                                    if ror_value is not None:
                                        if (min_ror is None or ror_value >= min_ror) and (max_ror is None or ror_value <= max_ror):
                                            call_pop = 1-(1 - norm.cdf((call_strike - stock_price) / (atm_iv * stock_price * math.sqrt(tte))))
                                            pop_percentage = call_pop * 100
                                            if (min_pop is None or pop_percentage >= min_pop) and (max_pop is None or pop_percentage <= max_pop):
                                                credit = current_price - next_price
                                                max_loss = long_call_strike - call_strike - credit
                                                ev = (call_pop * credit) - ((1 - call_pop) * max_loss)
                                                if min_ev is None or ev >= min_ev:
                                                    max_pain_strike = calculate_max_pain(options_chain, options_chain, stock_price)
                                                    composite_score = calculate_composite_score(stock_price, call_strike, max_pain_strike, "Call", transformed_safety_score)
                                                    if (min_score is None or (composite_score is not None and composite_score >= min_score)) and composite_score <= 100:
                                                        option_data = {
                                                            "ticker": ticker,
                                                            "stock_price": f"${stock_price:.2f}",
                                                            "side": "Call",
                                                            "short_strike": f"${float(call['Strike']):.1f}",
                                                            "long_strike": f"${float(long_call['Strike']):.1f}",
                                                            "ror": ror_value,
                                                            "pop": pop_percentage,
                                                            "ev": f"${ev:.2f}" if ev >= 0 else f"-${abs(ev):.2f}",
                                                            "execution": f"${credit:.2f}",
                                                            "expiration_date": expiration_date,
                                                            "max_pain_strike": f"${max_pain_strike:.1f}" if max_pain_strike is not None else "N/A",
                                                            "composite_score": float(composite_score) if composite_score is not None else None
                                                        }
                                                        
                                                        if option_data['short_strike'] not in best_options or option_data['ror'] > best_options[option_data['short_strike']]['ror']:
                                                            best_options[option_data['short_strike']] = option_data

                    if option_type in ['put','puts','both']:
                        sorted_puts = sorted(puts_chain, key=lambda x: float(x['Strike']), reverse=True)
                        
                        for i in range(len(sorted_puts)):
                            put = sorted_puts[i]
                            put_strike = float(put['Strike'])
                            
                            if put_strike <= stock_price:
                                for j in range(1, min(11, len(sorted_puts) - i)):
                                    long_put = sorted_puts[i+j]
                                    long_put_strike = float(long_put['Strike'])
                                    current_price = float(put['Bid'])
                                    next_price = float(long_put['Ask'])
                                    ror_value = calculate_ror_for_column(current_price, next_price, put_strike, long_put_strike, stock_price)
                                    total_trades_considered += 1
                                    if ror_value is not None:
                                        if (min_ror is None or ror_value >= min_ror) and (max_ror is None or ror_value <= max_ror):
                                            put_pop = norm.cdf((stock_price - put_strike) / (atm_iv * stock_price * math.sqrt(tte)))
                                            pop_percentage = put_pop * 100
                                            if (min_pop is None or pop_percentage >= min_pop) and (max_pop is None or pop_percentage <= max_pop):
                                                credit = current_price - next_price
                                                max_loss = put_strike - long_put_strike - credit
                                                ev = (put_pop * credit) - ((1 - put_pop) * max_loss)
                                                if min_ev is None or ev >= min_ev:
                                                    max_pain_strike = calculate_max_pain(options_chain, options_chain, stock_price)
                                                    composite_score = calculate_composite_score(stock_price, put_strike, max_pain_strike, "Put", transformed_safety_score)
                                                    if (min_score is None or (composite_score is not None and composite_score >= min_score)) and composite_score <= 100:
                                                        option_data = {
                                                            "ticker": ticker,
                                                            "stock_price": f"${stock_price:.2f}",
                                                            "side": "Put",
                                                            "short_strike": f"${float(put['Strike']):.1f}",
                                                            "long_strike": f"${float(long_put['Strike']):.1f}",
                                                            "ror": ror_value,
                                                            "pop": pop_percentage,
                                                            "ev": f"${ev:.2f}" if ev >= 0 else f"-${abs(ev):.2f}",
                                                            "execution": f"${credit:.2f}",
                                                            "expiration_date": expiration_date,
                                                            "max_pain_strike": f"${max_pain_strike:.1f}" if max_pain_strike is not None else "N/A",
                                                            "composite_score": float(composite_score) if composite_score is not None else None
                                                        }
                                                        
                                                        if option_data['short_strike'] not in best_options or option_data['ror'] > best_options[option_data['short_strike']]['ror']:
                                                            best_options[option_data['short_strike']] = option_data

                    # Add the best options to all_options_data
                    for option in best_options.values():
                        option['ror'] = f"{round(option['ror'])}%"  # Format ROR as string
                        option['pop'] = f"{round(option['pop'])}%"  # Format POP as string
                        all_options_data.append(option)

                except (KeyError, ValueError, TypeError) as e:
                    logging.error(f"Error processing options data for {ticker}: {e}")
                    continue

    log_incomplete_data(incomplete_data_tickers, len(tickers))
    print(f"Logging completed. Incomplete tickers: {incomplete_data_tickers}")

    def get_score(item):
        return item['composite_score'] if item['composite_score'] is not None else float('-inf')

    all_options_data.sort(key=get_score, reverse=True)

    return list({(d['ticker'], d['side'], d['short_strike'], d['long_strike']): d for d in all_options_data}.values()), total_trades_considered





def add_all_to_watchlist(options_data):
    added_count = 0
    pb = Pushbullet(Config.PUSHBULLET_API_KEY)
    for item in options_data:
        result, message = add_to_watchlist(item, send_notification=False)  # Don't send individual notifications
        if result:
            added_count += 1
            try:
                side_abbr = "C" if item['side'].lower() == "call" else "P"
                stock_price_rounded = round(float(item['stock_price'].replace('$', '')), 1)
                ror_rounded = round(float(item['ror'].rstrip('%')))
                pop_rounded = round(float(item['pop'].rstrip('%')))
                
                title = f"{item['ticker']}-{side_abbr}-{stock_price_rounded:.1f}/{item['short_strike']}/{item['long_strike']}"
                
                # Format EV with the minus sign before the dollar sign when negative
                ev = float(item['ev'].replace('$', '').replace('-', ''))
                ev_formatted = f"-${ev:.2f}" if '-' in item['ev'] else f"${ev:.2f}"
                
                message = f"{ev_formatted}/"
                message += f"{round(item['composite_score']) if item['composite_score'] not in ['N/A', None] else 'N/A'}/"
                message += f"{ror_rounded}%/{pop_rounded}%/{item['execution']}"
                
                pb.push_note(title, message)
                logging.info(f"Sent Pushbullet notification for {item['ticker']}")
            except PushbulletError as e:
                logging.error(f"Error sending Pushbullet notification: {e}")

    if added_count > 0:
        set_update_flag()
    return added_count


@research_bp.route('/clear_filters', methods=['POST'])
def clear_filters():
    default_filters = {
        'expiration_date': (datetime.today() + timedelta(days=(4 - datetime.today().weekday() + 7) % 7)).strftime('%Y-%m-%d'),
        'option_type': 'both',
        'min_pop': 'off',
        'max_pop': 'off',
        'min_ror': '3',
        'max_ror': '50',
        'min_ev': 'off',
        'min_score': 'off',
        'auto_fetch_interval': 'off',
    }
    session['research_filters'] = default_filters
    session['auto_fetch_interval'] = 'off'
    return jsonify({"status": "success", "message": "Filters cleared"})

@research_bp.route('/get_upcoming_earnings/<period>', methods=['GET'])
@debug_output
def get_upcoming_earnings(period):
    try:
        est = pytz.timezone('US/Eastern')
        now = datetime.now(est)
        today = now.date()
        current_weekday = today.weekday()

        if period == 'this_week':
            start_date = today
            days_until_friday = (4 - current_weekday) % 7
            end_date = today + timedelta(days=days_until_friday)
        elif period == 'next_week':
            days_until_friday = (4 - current_weekday) % 7
            this_friday = today + timedelta(days=days_until_friday)
            start_date = this_friday + timedelta(days=3)  # Next Monday
            end_date = start_date + timedelta(days=4)  # Next Friday
        else:
            return jsonify({"error": "Invalid period specified"}), 400

        logging.info(f"Period: {period}")
        logging.info(f"Current date and time (EST): {now}")
        logging.info(f"Start date: {start_date}")
        logging.info(f"End date: {end_date}")

        earnings_data = get_tickers_with_upcoming_earnings_for_period(start_date, end_date)
        
        # Extract only the tickers from the earnings data
        tickers = [ticker for ticker, _, _ in earnings_data]

        logging.info(f"Returning {len(tickers)} tickers with upcoming earnings for {period}")
        logging.info(f"First 5 tickers: {tickers[:5]}")

        return jsonify(tickers)

    except Exception as e:
        logging.error(f"Error in get_upcoming_earnings route: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500
