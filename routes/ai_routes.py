from flask import Blueprint, jsonify, request, make_response, current_app, Response
from services.trade_analysis import comprehensive_trade_analysis
from services.market_data import fetch_options_chain, fetch_strike_prices, fetch_stock_price, fetch_expiration_dates
import logging
from datetime import datetime, timedelta, time, date
from services.trade_metrics import determine_short_long_strikes, calculate_trade_metrics, fetch_stock_price_for_typebot, calculate_initial_trade_metrics
import os
from scipy.stats import norm
import math
from services.earnings_utils import format_earnings_info
import json
from services.options_calculator import calculate_max_pain
import re
import hashlib
import pytz
from services.safety_score import calculate_safety_score
from redis import Redis
from redis.exceptions import RedisError
from utils.cache import local_cache
from test_ai import init_s3_client, upload_image
from cachetools import TTLCache
from services.indicators import fetch_and_calculate_indicators
from services.chart_generator import generate_trade_chart
from sync_to_sheets import update_analysis_sheet, send_analysis_notification, process_analysis_result
from utils.shared_functions import format_analysis_text, clean_price, deepseek_analysis, parse_ai_response
from werkzeug.datastructures import Headers
from celery_app import process_analysis_result_task
from celery_config import celery as celery_app
from celery.exceptions import CeleryError
from services.earnings_data import get_tickers_with_upcoming_earnings_for_period, get_next_earnings_date, get_next_earnings_for_ticker, get_top_trades, add_or_update_high_score_trade, DB_NAME, clean_leaderboard_before_display
from sqlalchemy import create_engine, text
import sqlite3
from services.ai import fetch_stocktwits_trending_tickers
from config import Config

redis_client = Redis(host='localhost', port=6379, db=0)

ip_cache = TTLCache(maxsize=1000, ttl=timedelta(minutes=5).total_seconds())

ai_bp = Blueprint('ai', __name__)

# Modify the existing routes to use the clean_ticker function

# Initialize S3 client
s3_client = init_s3_client()
if not s3_client:
    logger.error("Failed to initialize S3 client in ai_routes.")

def create_analysis_data(analysis_input, analysis_result):
    calculated_metrics = analysis_input['calculated_metrics']
    formatted_metrics = analysis_input['formatted_metrics']
    user_ip = analysis_input.get('user_ip', 'Unknown')
    logging.info(f"Creating analysis data with user IP: {user_ip}")
    
    # Check for earnings info in multiple places
    er_info = (
        analysis_result.get('analysis_data', {}).get('Earnings Info') or
        analysis_input.get('Earnings Info') or 
        analysis_input.get('er_info') or 
        'No upcoming earnings data available'
    )
    logging.info(f"Found er_info: {er_info}")
    
    return {
        'Date of Analysis': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        'Ticker': calculated_metrics['ticker'],
        'Side': calculated_metrics['side'],
        'Short Strike': formatted_metrics['short_strike'],
        'Long Strike': formatted_metrics['long_strike'],
        'Current Stock Price': formatted_metrics['stock_price'],
        'Expiration Date': calculated_metrics['expiration_date'],
        'Analysis Score': analysis_result.get('confidence_score', 'N/A'),
        'Anthropic Confidence': analysis_result.get('Anthropic_confidence', 'N/A'),
        'DeepSeek Confidence': analysis_result.get('DeepSeek_confidence', 'N/A'),
        'GPT-4o mini Confidence': analysis_result.get('GPT4o_mini_confidence', 'N/A'),
        'Composite Score': formatted_metrics.get('composite_score', 'N/A'),
        'Days to ER': calculated_metrics.get('days_to_er', 'N/A'),
        'Implied Volatility': formatted_metrics['iv'],
        'Next Earnings Date': calculated_metrics.get('next_earnings_date', 'N/A'),
        'Earnings Time': calculated_metrics.get('earnings_time', 'N/A'),
        'ER Info': er_info,
        'ROR': formatted_metrics['ror'],
        'EV': formatted_metrics['ev'],
        'POP': formatted_metrics['pop'],
        'Max Pain Strike': formatted_metrics.get('max_pain', 'N/A'),
        'Analysis Text': analysis_result.get('analysis', 'N/A'),
        'Emoji Recommendation': analysis_result.get('emoji_recommendation', 'N/A'),
        'Chart URL': analysis_result.get('chart_url') or analysis_input.get('chart_url', 'N/A'),
        'Analysis Source': analysis_input.get('analysis_source', f"{analysis_input.get('user_ip', 'Unknown')}"),
        'RSI': analysis_result.get('analysis_data', {}).get('RSI', 'N/A'),
        'Supertrend': analysis_result.get('analysis_data', {}).get('Supertrend', 'N/A'),
        'Full Prompt': analysis_result.get('analysis_data', {}).get('Full Prompt', 'N/A')
    }

    logging.info(f"Created analysis data: {json.dumps(analysis_data, indent=2)}")
    return analysis_data

@ai_bp.route('/test_ai_analysis', methods=['POST'])
def test_ai_analysis():
    trade_data = request.json
    trade_data['ticker'] = clean_ticker(trade_data['ticker'])
    
    # Get the IP address of the user
    user_ip = get_client_ip()
    
    # Create a cache key based on the input data
    cache_key = f"analysis_{trade_data['ticker']}_{trade_data['side']}_{trade_data['short_strike']}_{trade_data['long_strike']}_{trade_data['expiration_date']}"
    
    # Check if we have a cached result
    cached_result = local_cache.get(cache_key)
    if cached_result:
        logging.info(f"Returning cached result for {cache_key}")
        return jsonify(cached_result)
    
    try:
        # Include the IP address in the analysis source
        trade_data['analysis_source'] = f'HTTP - IP: {user_ip}'
        
        analysis = comprehensive_trade_analysis(trade_data)
        if analysis is None:
            return jsonify({"error": "Analysis returned None"}), 500
        
        analysis = process_chart_and_upload(analysis, trade_data)
        
        # Ensure the ticker is present in the result
        if 'Ticker' not in analysis:
            analysis['Ticker'] = trade_data['ticker']
        
        # Verify that the analyzed ticker matches the input ticker
        if analysis.get('Ticker') != trade_data['ticker']:
            logging.warning(f"Mismatch in analyzed ticker. Expected: {trade_data['ticker']}, Got: {analysis.get('Ticker')}")
            analysis['Ticker'] = trade_data['ticker']  # Force the correct ticker
        
        # Prepare data for the Analysis sheet and notification
        analysis_data = create_analysis_data(trade_data, analysis)
        
        # Process the analysis result (update sheet and send notification)
        if not analysis.get('processed', False):
            process_analysis_result(analysis_data)
            analysis['processed'] = True
        
        # Increment the counter after successful analysis
        increment_analysis_count(user_ip)
        
        # Cache the result for 10 minutes
        local_cache.set(cache_key, {"statusCode": 200, "data": analysis}, expiration=timedelta(minutes=10))
        
        return jsonify({
            "statusCode": 200,
            "data": analysis
        })
    except Exception as e:
        logging.error(f"Error in AI analysis: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500

@ai_bp.route('/typebot_analysis', methods=['POST'])
def typebot_analysis():
    data = request.json
    logging.info(f"Received data from Typebot: {data}")

    # Extract user IP
    user_ip = data.get('user_ip', 'Unknown')
    logging.info(f"Extracted user IP: {user_ip}")

    # Extract required fields with default values
    ticker = clean_ticker(data.get('ticker', ''))
    side_input = data.get('side')
    short_strike = data.get('short_strike')
    long_strike = data.get('long_strike')
    expiration_date = data.get('expiration_date')
    stock_price = data.get('stock_price')
    chart_url = data.get('chart_url')

    # Validate required fields
    if not all([ticker, side_input, short_strike, long_strike, expiration_date, stock_price]):
        return jsonify({"error": "Missing required fields"}), 400

    try:
        # Try to parse the date in different formats
        try:
            # Try "MM/DD/YYYY" or "MM/DD/YY" format first
            date_obj = datetime.strptime(expiration_date, "%m/%d/%Y")
        except ValueError:
            try:
                date_obj = datetime.strptime(expiration_date, "%m/%d/%y")
            except ValueError:
                # If that fails, try "Mmm. DDth - 'YY" format
                expiration_date = expiration_date.replace('st', '').replace('nd', '').replace('rd', '').replace('th', '')
                date_obj = datetime.strptime(expiration_date, "%b. %d - '%y")

        # Convert to "YYYY-MM-DD" format
        iso_date = date_obj.strftime("%Y-%m-%d")

        # Determine side based on the input
        if side_input == "Bearish - Call Credit Spread":
            side = "short_call"
        elif side_input == "Bullish - Put Credit Spread":
            side = "short_put"
        else:
            return jsonify({"error": "Invalid side input"}), 400

        # Convert strikes to float, removing '$' if present
        short_strike = float(short_strike.replace('$', '')) if isinstance(short_strike, str) else float(short_strike)
        long_strike = float(long_strike.replace('$', '')) if isinstance(long_strike, str) else float(long_strike)
        stock_price = float(stock_price.replace('$', '')) if isinstance(stock_price, str) else float(stock_price)

        logging.info(f"Calculating initial trade metrics for: Ticker: {ticker}, Stock Price: {stock_price}, Side: {side}, Short Strike: {short_strike}, Long Strike: {long_strike}, Expiration: {iso_date}")

        calculated_metrics, formatted_metrics = calculate_initial_trade_metrics(
            ticker, stock_price, side, short_strike, long_strike, iso_date
        )
        trade_metrics = calculate_trade_metrics(calculated_metrics)

        # Combine the results into a single dictionary
        analysis_input = {
            'ticker': ticker,
            'stock_price': stock_price,
            'side': side,
            'short_strike': short_strike,
            'long_strike': long_strike,
            'chart_url': chart_url,
            'expiration_date': iso_date,
            'calculated_metrics': calculated_metrics,
            'formatted_metrics': formatted_metrics,
            'trade_metrics': trade_metrics,
            'user_ip': user_ip
        }
        logging.info(f"Created analysis_input with user_ip: {json.dumps(analysis_input, indent=2)}")

        # Ensure er_info is included in the analysis_input
        analysis_input['er_info'] = data.get('er_info', "No upcoming earnings data available")

        # Perform the comprehensive analysis
        analysis_result = comprehensive_trade_analysis(analysis_input)
        if 'analysis_data' in analysis_result and 'Earnings Info' in analysis_result['analysis_data']:
            analysis_input['Earnings Info'] = analysis_result['analysis_data']['Earnings Info']

        # Use the chart_url from the analysis_result
        chart_url = analysis_result.get('chart_url') or data.get('chart_url', 'N/A')
        analysis_result['chart_url'] = chart_url

        analysis_result = process_chart_and_upload(analysis_result, analysis_input)
        analysis_data = create_analysis_data(analysis_input, analysis_result)
        analysis_data['Chart URL'] = chart_url  # Ensure the chart URL is in analysis_data

        typebot_result = format_result_for_typebot(analysis_result, analysis_input, trade_metrics)
        if 'er_info' not in typebot_result['data'] or not typebot_result['data']['er_info']:
            typebot_result['data']['er_info'] = analysis_input.get('Earnings Info') or "No upcoming earnings data available"


        # Ensure er_info is included in the response
        if 'er_info' not in typebot_result['data'] or not typebot_result['data']['er_info']:
            typebot_result['data']['er_info'] = analysis_input['er_info']

        # Queue the background task
        try:
            task = process_analysis_result_task.delay(analysis_data)
            logging.info(f"Background task queued with ID: {task.id}")
            typebot_result['task_id'] = task.id
        except CeleryError as ce:
            logging.error(f"Celery error when queueing task: {ce}")
        except Exception as e:
            logging.error(f"Unexpected error when queueing task: {e}")

        # Increment the counter after successful analysis
        increment_analysis_count(user_ip)

        # Return the response immediately
        return jsonify(typebot_result)

    except ValueError as e:
        logging.error(f"Error parsing date or values: {str(e)}")
        return jsonify({"error": f"Invalid date format or values: {str(e)}"}), 400
    except Exception as e:
        logging.error(f"Error in typebot_analysis: {str(e)}", exc_info=True)
        return jsonify({"error": f"An error occurred during analysis: {str(e)}"}), 500


def process_chart_and_upload(analysis, trade_data):
    if 'chart_path' in analysis:
        try:
            chart_link = upload_image(analysis['chart_path'], trade_data, analysis)
            if chart_link:
                analysis['chart_url'] = chart_link
                logging.info(f"Generated chart uploaded to S3: {chart_link}")
            else:
                raise ValueError("Failed to upload chart to S3")
        except Exception as e:
            logging.error(f"Error uploading chart to S3: {e}")
            analysis['chart_url'] = "Error uploading chart to S3"
        finally:
            try:
                if os.path.exists(analysis['chart_path']):
                    os.remove(analysis['chart_path'])
                    logging.info(f"Removed temporary chart file: {analysis['chart_path']}")
            except Exception as e:
                logging.error(f"Error removing temporary chart file: {e}")
            analysis.pop('chart_path', None)
    else:
        logging.warning(f"No chart path found for {trade_data['ticker']}")
        analysis['chart_url'] = "No chart generated"
    return analysis



def format_result_for_typebot(analysis_result, trade_data, trade_metrics):
    calculated_metrics = trade_data['calculated_metrics']
    formatted_metrics = trade_data['formatted_metrics']

    # Round ROR and POP to whole numbers
    ror = round(float(formatted_metrics['ror'].rstrip('%')))
    pop = round(float(formatted_metrics['pop'].rstrip('%')))
    
    formatted_analysis = format_analysis_text(analysis_result.get('analysis', ''))

    # Create a human-readable earnings info sentence
    earnings_info = format_earnings_info(
        calculated_metrics.get('next_earnings_date'),
        calculated_metrics.get('earnings_time'),
        calculated_metrics.get('days_to_er')
    )
    # Ensure er_info is included
    er_info = (
        analysis_result.get('analysis_data', {}).get('Earnings Info') or
        trade_data.get('Earnings Info') or
        trade_data.get('er_info') or
        "No upcoming earnings data available"
    )
    composite_score = analysis_result.get('composite_score', 'N/A')
    if composite_score not in ['N/A', None]:
        composite_score = round(float(composite_score), 1)

    return {
        'statusCode': 200,
        'data': {
            'analysis': formatted_analysis,  # Use the formatted analysis here
            'chart_url': analysis_result.get('chart_url'),
            'confidence_score': analysis_result.get('confidence_score'),
            'anthropic_confidence': analysis_result.get('Anthropic_confidence', 'N/A'),
            'deepseek_confidence': analysis_result.get('DeepSeek_confidence', 'N/A'),
            'ticker': calculated_metrics['ticker'],
            'side': calculated_metrics['side'],
            'short_strike': formatted_metrics['short_strike'],
            'long_strike': formatted_metrics['long_strike'],
            'expiration_date': calculated_metrics['expiration_date'],
            'stock_price': formatted_metrics['stock_price'],
            'ror': f"{ror}%",  
            'er_info': er_info,
            'category_scores': analysis_result.get('category_scores', {}),
            'earnings_info': er_info,  
            'pop': f"{pop}%",  
            'ev': formatted_metrics['ev'],
            'max_pain_strike': formatted_metrics.get('max_pain', 'N/A'),
            'composite_score': formatted_metrics.get('composite_score', 'N/A'),
            'emoji_recommendation': analysis_result.get('emoji_recommendation', 'N/A'),
            'atm_iv': formatted_metrics['iv'],
            'earnings_info': earnings_info,  
            'execution': trade_metrics.get('execution', 'N/A')
        }
    }

@ai_bp.route('/get_expiration_dates', methods=['POST'])
def get_expiration_dates():
    try:
        data = request.json
        dirty_ticker = data.get('ticker')
        
        if not dirty_ticker:
            return jsonify({"error": "No ticker provided"}), 400

        # Clean the ticker
        cleaned_ticker = clean_ticker(dirty_ticker)
        
        dates = fetch_expiration_dates(cleaned_ticker)
        
        if not dates:
            return jsonify({"error": f"No expiration dates found for {cleaned_ticker}"}), 404
        
        # Get today's date
        today = date.today()
        
        # Filter and format the dates
        formatted_dates = []
        for date_str in dates:
            original_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            
            # Skip dates in the past
            if original_date < today:
                continue
            
            # Format month
            month = original_date.strftime('%b')
            
            # Format day with ordinal suffix
            day = original_date.day
            if 4 <= day <= 20 or 24 <= day <= 30:
                suffix = "th"
            else:
                suffix = ["st", "nd", "rd"][day % 10 - 1]
            
            # Format year
            year = original_date.strftime("'%y")
            
            # Combine all parts
            formatted_date = f"{month}. {day}{suffix} - {year}"
            
            formatted_dates.append({
                "id": date_str,  # Keep the original format as ID
                "content": formatted_date  # Use new format for display
            })
        
        return jsonify({
            "cleaned_ticker": cleaned_ticker,
            "dates": formatted_dates
        })
    except Exception as e:
        logging.error(f"Error in get_expiration_dates: {str(e)}")
        return jsonify({"error": f"An error occurred while fetching expiration dates"}), 500

def clean_ticker(ticker_input):
    """
    Cleans the ticker input by removing any ER date information.
    Example: "AAPL - 07/30 AMC" becomes "AAPL"
    """
    return ticker_input.split(' - ')[0].strip()

@ai_bp.route('/get_stock_info/<ticker>', methods=['GET'])
def get_stock_info(ticker):
    try:
        logging.info(f"Fetching stock info for {ticker}")
        ticker = clean_ticker(ticker)
        logging.info(f"Cleaned ticker: {ticker}")
        
        # Fetch current stock price
        logging.info(f"Fetching stock price for {ticker}")
        stock_price, price_info = fetch_stock_price(ticker)
        logging.info(f"Fetched stock price: {stock_price}, price info: {price_info}")
        
        # Fetch indicators
        logging.info(f"Fetching indicators for {ticker}")
        trend, rsi, intraday_change = fetch_and_calculate_indicators(ticker)
        logging.info(f"Fetched indicators - trend: {trend}, RSI: {rsi}, intraday change: {intraday_change}")
        
        if stock_price is None or trend is None:
            return jsonify({"error": f"Unable to fetch data for {ticker}"}), 404
        
        # Capitalize the first letter of the trend
        capitalized_trend = trend.capitalize() if trend else None
        
        return jsonify({
            "ticker": ticker,
            "current_price": f"${stock_price:.2f}",
            "trend": capitalized_trend,
            "rsi": round(rsi) if rsi is not None else None,
            "intraday_change": f"{intraday_change:.2f}%" if intraday_change is not None else None
        })
    except Exception as e:
        logging.error(f"Error fetching stock info for {ticker}: {str(e)}")
        return jsonify({"error": f"An error occurred while fetching stock info for {ticker}"}), 500

@ai_bp.route('/fetch_long_strikes', methods=['POST'])
def fetch_long_strikes():
    logging.info(f"Received request data: {request.args}")
    try:
        # Get parameters from query string
        ticker = clean_ticker(request.args.get('ticker', ''))
        side_input = request.args.get('side')
        expiration_date = request.args.get('expiration_date')
        short_strike = request.args.get('short_strike')

        # Check if all required fields are present and not empty
        if not all([ticker, side_input, expiration_date, short_strike]):
            missing_fields = [field for field in ['ticker', 'side', 'expiration_date', 'short_strike'] if not request.args.get(field)]
            return jsonify({'error': f'Missing or empty required fields: {", ".join(missing_fields)}'}), 400

        # Remove '$' if present and convert to float
        short_strike = float(short_strike.replace('$', '').strip() if isinstance(short_strike, str) else short_strike)

        # Convert the date from "Sep. 20th - '24" format to "YYYY-MM-DD"
        try:
            expiration_date = re.sub(r'(\d+)(st|nd|rd|th)', r'\1', expiration_date)
            date_obj = datetime.strptime(expiration_date, "%b. %d - '%y")
            iso_date = date_obj.strftime("%Y-%m-%d")
        except ValueError:
            try:
                datetime.strptime(expiration_date, "%Y-%m-%d")
                iso_date = expiration_date
            except ValueError:
                return jsonify({'error': 'Invalid expiration date format.'}), 400

        # Extract the option type and bias from the side input
        option_type = 'call' if 'Call' in side_input else 'put'
        is_bullish = 'Bullish' in side_input

        # Fetch the strike prices
        strikes, _, _ = fetch_strike_prices(ticker, iso_date, option_type)
        
        if strikes is None:
            return jsonify({'error': 'Failed to fetch strike prices'}), 400
        elif not strikes:
            return jsonify({'strikes': []}), 200

        # Filter strikes based on the short strike and strategy
        if is_bullish:  # Put Credit Spread
            filtered_strikes = [strike for strike in strikes if strike < short_strike]
            sorted_strikes = sorted(filtered_strikes, reverse=True)  # Descending for puts
        else:  # Call Credit Spread
            filtered_strikes = [strike for strike in strikes if strike > short_strike]
            sorted_strikes = sorted(filtered_strikes)  # Ascending for calls

        # Format strikes for Typebot
        formatted_strikes = [{'id': str(strike), 'content': f"${strike:.1f}"} for strike in sorted_strikes]

        return jsonify({'strikes': formatted_strikes})

    except ValueError as ve:
        logging.error(f"ValueError in fetch_long_strikes: {str(ve)}")
        return jsonify({'error': f"Invalid short strike value: {short_strike}"}), 400
    except Exception as e:
        logging.error(f"Error in fetch_long_strikes: {str(e)}", exc_info=True)
        return jsonify({'error': str(e)}), 500

@ai_bp.route('/calculate_initial_metrics', methods=['POST'])
def calculate_initial_metrics():
    data = request.json
    try:
        ticker = data['ticker']
        side = data['side']
        short_strike = data['short_strike']
        long_strike = data['long_strike']
        expiration_date = data['expiration_date']
        stock_price = data['stock_price']

        calculated_metrics, formatted_metrics = calculate_initial_trade_metrics(
            ticker, 
            stock_price, 
            side, 
            short_strike, 
            long_strike, 
            expiration_date
        )

        # Return both calculated and formatted metrics
        return jsonify({
            "statusCode": 200, 
            "data": {
                "calculated_metrics": calculated_metrics,
                "formatted_metrics": formatted_metrics
            }
        }), 200
    except KeyError as e:
        logging.error(f"Missing required field: {str(e)}")
        return jsonify({"error": f"Missing required field: {str(e)}"}), 400
    except Exception as e:
        logging.error(f"Error calculating initial metrics: {str(e)}")
        return jsonify({"error": str(e)}), 500

@ai_bp.route('/process_selected_strike', methods=['POST'])
def process_selected_strike():
    data = request.json
    logging.info(f"Received data: {data}")
    try:
        selected_strike = data.get('selected_strike')
        ticker = data.get('ticker')
        expiration_date = data.get('expiration_date')
        side_input = data.get('side')  # Make sure this is included in the request

        if not all([selected_strike, ticker, expiration_date, side_input]):
            return jsonify({'error': 'Missing required fields'}), 400

        # Determine the option type based on the side input
        option_type = 'call' if 'Call' in side_input else 'put'
        is_bullish = 'Bullish' in side_input

        # Convert the date from "Jul. 26th - '24" format to "YYYY-MM-DD"
        expiration_date = expiration_date.replace('st', '').replace('nd', '').replace('rd', '').replace('th', '')
        date_obj = datetime.strptime(expiration_date, "%b. %d - '%y")
        iso_date = date_obj.strftime("%Y-%m-%d")

        # Parse the selected strike string with the new format
        pattern = r'\$(\d+\.\d+)/\$(\d+\.\d+) \(ROR: (\d+)%, POP: (\d+)%, EV: (-?\$\d+\.\d+)\)'
        match = re.match(pattern, selected_strike)
        
        if not match:
            return jsonify({'error': 'Invalid format for selected strike'}), 400

        short_strike, long_strike, ror, pop, ev = match.groups()
        short_strike = float(short_strike)
        long_strike = float(long_strike)
        ror = float(ror)
        pop = float(pop)
        ev = float(ev.replace('$', ''))

        # Fetch necessary data
        stock_price, _ = fetch_stock_price(ticker)
        options_chain, _, _ = fetch_options_chain(ticker, iso_date)

        if not options_chain:
            return jsonify({'error': 'Failed to fetch options chain'}), 400

        # Calculate additional metrics
        width = abs(long_strike - short_strike)
        min_credit = (ror / 100) * width * 100
        max_loss = abs((width * 100) - min_credit)

        # Calculate IV (using ATM option)
        atm_option = min(options_chain['Strike'], key=lambda x: abs(float(x) - stock_price))
        iv = float(options_chain['IV'][options_chain['Strike'].index(atm_option)]) * 100

        # Calculate Max Pain
        try:
            max_pain = calculate_max_pain(options_chain, options_chain, stock_price)
        except Exception as e:
            logging.error(f"Error calculating max pain: {e}")
            max_pain = None

        # Calculate composite score
        try:
            if max_pain is not None:
                dist_to_max_pain = (stock_price - max_pain) / max_pain * 100
                dist_of_short_strike_to_max_pain = (short_strike - max_pain) / max_pain * 100
                if option_type == 'call':
                    risk_factor = dist_to_max_pain - dist_of_short_strike_to_max_pain
                else:
                    risk_factor = dist_of_short_strike_to_max_pain - dist_to_max_pain
                initial_composite_score = -risk_factor

                # Fetch the safety score
                safety_data = calculate_safety_score(ticker)
                transformed_safety_score = safety_data['transformed_score'] if safety_data else 1.0

                # Calculate the new composite score
                composite_score = round(initial_composite_score * transformed_safety_score, 1)
            else:
                composite_score = None
        except Exception as e:
            logging.error(f"Error calculating composite score: {e}")
            composite_score = None

        processed_data = {
            'ticker': ticker,
            'expiration_date': iso_date,
            'side': 'put' if is_bullish else 'call',  # Add this line
            'short_strike': f"${short_strike:.1f}",
            'long_strike': f"${long_strike:.1f}",   
            'ror': f"{round(ror)}%",
            'pop': f"{round(pop)}%",
            'ev': f"${ev:.2f}" if ev >= 0 else f"-${abs(ev):.2f}",  
            'min_credit': f"${round(min_credit)}",  
            'max_loss': f"${max_loss:.1f}",         
            'max_pain': f"${max_pain:.1f}" if max_pain is not None else "N/A",
            'iv': f"{round(iv)}%",                  
            'composite_score': f"{composite_score}" if composite_score is not None else "N/A"
        }
        # Fetch and format the next earnings date
        next_earnings = get_next_earnings_for_ticker(ticker)
        if next_earnings:
            processed_data['next_earnings'] = f"ER: {next_earnings}"
        else:
            processed_data['next_earnings'] = ""  # Blank space if no ER info

        # Check if OI data is available
        oi_available = options_chain and any(oi != 0 for oi in options_chain.get('Open Interest', []))
        if not oi_available:
            processed_data['oi_warning'] = f"No open interest data available for {ticker} on {iso_date}. Chart will show price history only."

        # Generate and upload chart
        try:
            logging.info(f"Attempting to generate chart for {ticker}")
            logging.debug(f"options_chain keys: {options_chain.keys()}")
            logging.debug(f"max_pain: {max_pain}")
            chart_path = generate_trade_chart(processed_data, options_chain, max_pain)
            logging.info(f"Chart generation result: {'Success' if chart_path else 'Failed'}")
            if chart_path:
                # Use the global s3_client here
                image_url = upload_image(chart_path, processed_data, {}, s3_client)
                os.remove(chart_path)  # Clean up the temporary file
                processed_data['chart_url'] = image_url
            else:
                image_url = None
                processed_data['chart_warning'] = "Failed to generate chart."
        except Exception as e:
            logging.error(f"Error generating or uploading chart: {e}", exc_info=True)
            image_url = None
            processed_data['chart_warning'] = f"Error generating chart: {str(e)}"

        processed_data['chart_url'] = image_url

        return jsonify({
            'status': 'success',
            'data': processed_data
        })

    except Exception as e:
        logging.error(f"Error processing selected strike: {str(e)}", exc_info=True)
        return jsonify({
            'status': 'error',
            'message': f"An error occurred while processing the selected strike: {str(e)}",
            'data': {
                'ticker': data.get('ticker'),
                'expiration_date': data.get('expiration_date'),
                'error': 'Processing error'
            }
        }), 500

@ai_bp.route('/fetch_short_strikes', methods=['POST'])
def fetch_short_strikes():
    logging.info(f"Received request data: {request.json}")
    try:
        data = request.json
        ticker = clean_ticker(data.get('ticker', ''))
        side_input = data.get('side')
        expiration_date = data.get('expiration_date')

        logging.info(f"Processing request for ticker: {ticker}, side: {side_input}, expiration: {expiration_date}")

        if not all([ticker, side_input, expiration_date]):
            missing_fields = [field for field in ['ticker', 'side', 'expiration_date'] if not data.get(field)]
            return jsonify({'error': f'Missing or empty required fields: {", ".join(missing_fields)}'}), 400

        # Convert the date from "Sep. 20th - '24" format to "YYYY-MM-DD"
        try:
            expiration_date = re.sub(r'(\d+)(st|nd|rd|th)', r'\1', expiration_date)
            date_obj = datetime.strptime(expiration_date, "%b. %d - '%y")
            iso_date = date_obj.strftime("%Y-%m-%d")
        except ValueError:
            try:
                datetime.strptime(expiration_date, "%Y-%m-%d")
                iso_date = expiration_date
            except ValueError:
                return jsonify({'error': 'Invalid expiration date format.'}), 400

        # Extract the option type and bias from the side input
        option_type = 'call' if 'Call' in side_input else 'put'
        is_bullish = 'Bullish' in side_input
        logging.info(f"Processed option_type: {option_type}, is_bullish: {is_bullish}")

        # Fetch the current stock price
        logging.info(f"Fetching stock price for {ticker}")
        stock_price, _ = fetch_stock_price(ticker)
        logging.info(f"Fetched stock price: {stock_price}")
        if stock_price is None:
            return jsonify({'error': 'Failed to fetch current stock price'}), 400

        # Fetch the options chain
        logging.info(f"Fetching options chain for {ticker}, expiration: {iso_date}")
        options_chain, _, _ = fetch_options_chain(ticker, iso_date)
        logging.info(f"Options chain fetched. Number of options: {len(options_chain['Symbol']) if 'Symbol' in options_chain else 'Unknown'}")
        if options_chain is None:
            return jsonify({'error': 'Failed to fetch options chain'}), 400

        # Calculate time to expiration
        today = datetime.today()
        tte_days = (datetime.strptime(iso_date, '%Y-%m-%d') - today).days
        tte = tte_days / 252 if tte_days > 0 else 1 / 252

        # Convert options chain to list of dictionaries
        all_options = [
            {key: options_chain[key][i] for key in options_chain.keys()}
            for i in range(len(options_chain['Symbol']))
        ]

        # Filter options based on the correct option type
        filtered_options = [opt for opt in all_options if opt['Option Side'].lower() == option_type]

        # Find the ATM option for IV
        atm_option = min(filtered_options, key=lambda x: abs(float(x['Strike']) - stock_price))
        atm_iv = float(atm_option['IV'])

        filtered_strikes = []
        for short_option in filtered_options:
            short_strike = float(short_option['Strike'])
            #logging.info(f"Checking short strike: {short_strike}, Stock price: {stock_price}")
            
            if (option_type == 'call' and short_strike > stock_price) or (option_type == 'put' and short_strike < stock_price):
                #logging.info(f"Found valid short strike: {short_strike}")
                
                potential_long_strikes = [
                    float(opt['Strike']) for opt in filtered_options 
                    if ((option_type == 'call' and float(opt['Strike']) > short_strike) or
                        (option_type == 'put' and float(opt['Strike']) < short_strike))
                ]
                #logging.info(f"Number of potential long strikes: {len(potential_long_strikes)}")

                best_long_strike = None
                best_metrics = {'ror': 0, 'pop': 0, 'ev': float('-inf'), 'credit': 0, 'max_loss': float('inf')}

                for long_strike in potential_long_strikes:
                    long_option = next((opt for opt in filtered_options if float(opt['Strike']) == long_strike), None)
                    if long_option:
                        # Debug: Print option details
                        #logging.info(f"Short option: Strike={short_strike}, Bid={short_option['Bid']}, Ask={short_option['Ask']}")
                        #logging.info(f"Long option: Strike={long_strike}, Bid={long_option['Bid']}, Ask={long_option['Ask']}")

                        # Credit calculation
                        short_bid = float(short_option['Bid'])
                        long_ask = float(long_option['Ask'])
                        credit = (short_bid - long_ask) * 100

                        #logging.info(f"Credit calculation: ({short_bid} - {long_ask}) * 100 = {credit}")

                        if option_type == 'put':
                            max_loss = (short_strike - long_strike) * 100 - credit
                        else:  # call
                            max_loss = (long_strike - short_strike) * 100 - credit

                        #logging.info(f"Max loss calculation: {max_loss}")
                        #logging.info(f"Long strike: {long_strike}, Credit: {credit}, Max Loss: {max_loss}")
                        
                        if max_loss > 0.01 and credit > 0:
                            ror = (credit / max_loss) * 100
                            #logging.info(f"ROR: {ror}")
                            
                            if 1 <= ror <= 200:
                                if option_type == 'call':
                                    pop = 1 - norm.cdf((math.log(stock_price / short_strike) + (0.5 * atm_iv**2) * tte) / (atm_iv * math.sqrt(tte)))
                                else:  # put
                                    pop = norm.cdf((math.log(stock_price / short_strike) + (0.5 * atm_iv**2) * tte) / (atm_iv * math.sqrt(tte)))
                                
                                pop_percentage = pop * 100
                                ev = ((pop * credit) - ((1 - pop) * max_loss)) / 100

                                #logging.info(f"POP: {pop_percentage}, EV: {ev}")

                                if ror > best_metrics['ror']:
                                    best_long_strike = long_strike
                                    best_metrics = {
                                        'ror': ror, 
                                        'pop': pop_percentage, 
                                        'ev': ev,
                                        'credit': credit,
                                        'max_loss': max_loss
                                    }
                            #logging.info(f"New best metrics found for long strike {long_strike}")

                if best_long_strike:
                    #logging.info(f"Selected best long strike: {best_long_strike}")
                    
                    # Calculate max pain here
                    max_pain_strike = calculate_max_pain(options_chain, options_chain, stock_price)
                    #logging.info(f"Calculated max pain strike: {max_pain_strike}")
                    
                    composite_score = None
                    if max_pain_strike:
                        dist_to_max_pain = (stock_price - max_pain_strike) / max_pain_strike * 100
                        dist_of_short_strike_to_max_pain = (short_strike - max_pain_strike) / max_pain_strike * 100
                        if option_type == 'call':
                            risk_factor = dist_to_max_pain - dist_of_short_strike_to_max_pain
                        else:
                            risk_factor = dist_of_short_strike_to_max_pain - dist_to_max_pain
                        composite_score = round(-risk_factor, 1)
                    #logging.info(f"Calculated composite score: {composite_score}")

                    filtered_strikes.append({
                        'short_strike': short_strike,
                        'long_strike': best_long_strike,
                        'ror': round(best_metrics['ror']),  # Changed to round without decimal places
                        'pop': round(best_metrics['pop']),  # Changed to round without decimal places
                        'ev': round(best_metrics['ev'], 2),
                        'min_credit': round(best_metrics['credit'], 2),
                        'max_loss': round(best_metrics['max_loss'], 2),
                        'max_pain': round(max_pain_strike, 2) if max_pain_strike else None,
                        'composite_score': composite_score
                    })
                #else:
                    #logging.info("No suitable long strike found")

        #logging.info(f"Number of filtered strikes: {len(filtered_strikes)}")

        # Sort strikes (OTM calls in descending order, OTM puts in ascending order)
        sorted_strikes = sorted(filtered_strikes, key=lambda x: x['short_strike'], reverse=(option_type == 'put'))

        # Format strikes for Typebot
        formatted_strikes = [
            {
                'id': str(strike['short_strike']),
                'content': f"${strike['short_strike']:.1f}/${strike['long_strike']:.1f} (ROR: {strike['ror']}%, POP: {strike['pop']}%, EV: {'-$' if strike['ev'] < 0 else '$'}{abs(strike['ev']):.2f})",
                'short_strike': strike['short_strike'],
                'long_strike': strike['long_strike'],
                'ror': round(strike['ror']),  # Rounded to whole number
                'pop': round(strike['pop']),
                'ev': strike['ev'],
                'min_credit': strike['min_credit'],
                'max_loss': strike['max_loss'],
                'max_pain': strike['max_pain'],
                'composite_score': strike['composite_score'],
                'iv': atm_iv * 100  # Assuming atm_iv is the implied volatility
            } for strike in sorted_strikes
        ]

        logging.info(f"Number of formatted strikes: {len(formatted_strikes)}")
        return jsonify({'strikes': formatted_strikes})

    except Exception as e:
        logging.error(f"Error in fetch_short_strikes: {str(e)}", exc_info=True)
        return jsonify({'error': str(e)}), 500

def hash_ip(ip):
    return hashlib.sha256(ip.encode()).hexdigest()

def get_client_ip():
    if request.headers.get('X-Forwarded-For'):
        return request.headers.get('X-Forwarded-For').split(',')[0].strip()
    elif request.headers.get('X-Real-IP'):
        return request.headers.get('X-Real-IP')
    return request.remote_addr


def increment_analysis_count(ip):
    if redis_client is None:
        logging.warning("Redis is not available. Skipping analysis count increment.")
        return
    
    try:
        logging.info(f"Actual IP before hashing: {ip}")
        hashed_ip = hash_ip(ip)
        
        # Store the IP in the cache
        ip_cache[hashed_ip] = ip
        
        logging.info(f"Incrementing count for hashed IP: {hashed_ip}")
        
        pipe = redis_client.pipeline()
        pipe.incr(f"analysis_count:{hashed_ip}")
        pipe.incr("total_analysis_count")
        pipe.sadd("unique_users", hashed_ip)
        pipe.expire(f"analysis_count:{hashed_ip}", 365*24*60*60)  # 365 days expiration
        results = pipe.execute()
        
        logging.info(f"Redis pipeline results: {results}")
        logging.info(f"New user count for {hashed_ip}: {results[0]}")
        logging.info(f"New total count: {results[1]}")
        
    except RedisError as e:
        logging.error(f"Redis error in increment_analysis_count: {e}")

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

@ai_bp.route('/get_trade_by_id/<int:trade_id>', methods=['GET'])
def get_trade_by_id_route(trade_id):
    trade = get_trade_by_id(trade_id)
    if trade:
        return jsonify(trade)
    else:
        return jsonify({"error": "Trade not found"}), 404

@ai_bp.route('/get_all_potential_trades', methods=['GET'])
def get_all_potential_trades_route():
    trades = get_all_potential_trades()
    return jsonify(trades)

@ai_bp.route('/get_random_potential_trade', methods=['GET'])
def get_random_potential_trade_route():
    trade = get_random_potential_trade()
    if trade:
        return jsonify(trade)
    else:
        return jsonify({"error": "No trades found"}), 404


@ai_bp.route('/get_analysis_count', methods=['GET', 'POST'])
def get_analysis_count():
    logging.info(f"Request method: {request.method}")
    logging.info(f"Request args: {request.args}")
    logging.info(f"Request form: {request.form}")
    logging.info(f"Request JSON: {request.json}")

    # Try to get user_ip from various sources
    user_ip = None
    if request.method == 'GET':
        user_ip = request.args.get('user_ip')
    elif request.method == 'POST':
        if request.is_json:
            user_ip = request.json.get('user_ip')
        else:
            user_ip = request.form.get('user_ip')

    # If we still don't have an IP, use 'Unknown'
    user_ip = user_ip or 'Unknown'
    
    logging.info(f"Received user_ip: {user_ip}")

    if user_ip == 'Unknown':
        # Try to get the IP from the headers
        user_ip = get_client_ip()
        logging.info(f"IP from headers: {user_ip}")

    if redis_client is None:
        logging.error("Redis client is not available")
        return jsonify({
            "error": "Redis is not available",
            "user_count": 0,
            "total_count": 0,
            "unique_users": 0
        }), 503

    try:
        hashed_ip = hash_ip(user_ip)
        
        # If we still don't have the IP, check the cache
        if user_ip == 'Unknown' and hashed_ip in ip_cache:
            user_ip = ip_cache[hashed_ip]
            logging.info(f"Retrieved IP from cache: {user_ip}")

        logging.info(f"Fetching count for IP: {user_ip}, Hashed IP: {hashed_ip}")

        user_count_key = f"analysis_count:{hashed_ip}"
        user_count = redis_client.get(user_count_key)
        if user_count is None:
            logging.warning(f"No user count found for key: {user_count_key}")
            user_count = 0
        else:
            user_count = int(user_count)

        total_count = redis_client.get("total_analysis_count")
        if total_count is None:
            logging.warning("No total count found in Redis")
            total_count = 0
        else:
            total_count = int(total_count)

        unique_users = redis_client.scard("unique_users")

        logging.info(f"Retrieved counts - User: {user_count}, Total: {total_count}, Unique: {unique_users}")

        return jsonify({
            "user_count": user_count,
            "total_count": total_count,
            "unique_users": unique_users
        })
    except RedisError as e:
        logging.error(f"Redis error in get_analysis_count: {e}", exc_info=True)
        return jsonify({
            "error": "Unable to retrieve analysis count due to a database error",
            "user_count": 0,
            "total_count": 0,
            "unique_users": 0
        }), 500
    except Exception as e:
        logging.error(f"Unexpected error in get_analysis_count: {e}", exc_info=True)
        return jsonify({
            "error": "An unexpected error occurred",
            "user_count": 0,
            "total_count": 0,
            "unique_users": 0
        }), 500

@ai_bp.route('/get_top_trades', methods=['GET'])
def get_top_trades_route():
    try:
        current_app.logger.info("Cleaning leaderboard before retrieving top trades")
        clean_leaderboard_before_display()

        current_app.logger.info("Retrieving top trades")
        trades = get_top_trades()
        
        current_app.logger.info(f"Retrieved {len(trades)} trades from database")
        
        if not trades:
            current_app.logger.info("No trades found in the database")
            return jsonify(["No trades found"]), 404

        formatted_trades = ["Go Back"]  # Add "Go Back" option as the first item
        for i, trade in enumerate(trades, start=1):
            try:
                ticker = trade['ticker']
                expiration_date = datetime.strptime(trade['expiration_date'], '%Y-%m-%d').strftime('%m/%d/%y')
                # Determine side based on strike prices
                side = 'C' if float(trade['short_strike']) < float(trade['long_strike']) else 'P'
                short_strike = f"${trade['short_strike']:.1f}"
                long_strike = f"${trade['long_strike']:.1f}"
                confidence_score = f"{int(trade['score'])}"
                pop = f"{int(trade['pop'])}"
                
                formatted_trade = f"{i}. {ticker}-{expiration_date}-{side}-{short_strike}/{long_strike}-{confidence_score}-{pop}%"
                formatted_trades.append(formatted_trade)
            except Exception as e:
                current_app.logger.error(f"Error formatting trade {trade}: {str(e)}")
                continue
        
        current_app.logger.info(f"Returning {len(formatted_trades) - 1} formatted trades")
        
        # Format the list as specified
        formatted_output = json.dumps(formatted_trades, indent=2)
        formatted_output = "[\n" + formatted_output[1:-1] + "\n]"
        
        return Response(formatted_output, mimetype='application/json')
    
    except Exception as e:
        current_app.logger.error(f"Error retrieving top trades: {str(e)}", exc_info=True)
        return jsonify(["An error occurred while retrieving top trades"]), 500

@ai_bp.route('/get_trending_tickers', methods=['GET'])
def get_trending_tickers():
    try:
        limit = request.args.get('limit', default=30, type=int)
        trending_tickers = fetch_stocktwits_trending_tickers(limit)
        
        if not trending_tickers:
            return jsonify({"error": "No trending tickers found"}), 404

        # Filter out tickers ending with ".X" and remove numbering
        filtered_tickers = ["Go Back"] + [ticker for ticker in trending_tickers if not ticker.endswith('.X')]

        # Format the list as specified
        formatted_output = json.dumps(filtered_tickers, indent=2)
        formatted_output = "[\n" + formatted_output[1:-1] + "\n]"
        
        return Response(formatted_output, mimetype='application/json')
    
    except Exception as e:
        logging.error(f"Error in get_trending_tickers: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500


@ai_bp.route('/analyze_trade', methods=['POST'])
def analyze_trade_route():
    try:
        data = request.json
        trade_string = data.get('trade_string')

        if not trade_string:
            return jsonify({"error": "No trade string provided"}), 400

        # Remove the number prefix
        trade_string = re.sub(r'^\d+\.\s*', '', trade_string)

        # Parse the trade string
        parts = trade_string.split('-')
        if len(parts) != 6:
            return jsonify({"error": "Invalid trade string format"}), 400

        ticker = parts[0]
        expiration = parts[1]
        side = parts[2]
        strikes = parts[3].split('/')
        short_strike = float(strikes[0].replace('$', ''))
        long_strike = float(strikes[1].replace('$', ''))
        confidence_score = int(parts[4])
        pop = int(parts[5][:-1])

        # Convert the expiration date to the format expected by typebot_analysis
        try:
            expiration_date = datetime.strptime(expiration, '%m/%d/%y')
        except ValueError:
            return jsonify({"error": f"Invalid expiration date format: {expiration}"}), 400

        formatted_expiration = expiration_date.strftime("%m/%d/%Y")

        side_input = "Bearish - Call Credit Spread" if side.upper() == 'C' else "Bullish - Put Credit Spread"

        # Fetch the current stock price
        stock_price, _ = fetch_stock_price(ticker)

        # Fetch earnings information
        try:
            er_info = get_next_earnings_date(ticker)
        except Exception as e:
            logging.warning(f"Error fetching earnings date for {ticker}: {str(e)}")
            er_info = None

        if er_info is None:
            if ticker.upper() in ['SPY', 'QQQ', 'IWM', 'DIA']:  # Add more ETFs as needed
                er_info = f"{ticker} is an ETF and does not have earnings dates."
            else:
                er_info = "No upcoming earnings data available"

        logging.info(f"ER info for {ticker}: {er_info}")

        # Prepare the data for typebot_analysis
        typebot_data = {
            'ticker': ticker,
            'side': side_input,
            'short_strike': str(short_strike),
            'long_strike': str(long_strike),
            'expiration_date': formatted_expiration,
            'stock_price': str(stock_price),
            'user_ip': request.remote_addr,
            'er_info': er_info
        }

        # Call typebot_analysis
        with current_app.test_request_context(json=typebot_data):
            response = typebot_analysis()

        # Check if the response is a tuple (error response)
        if isinstance(response, tuple):
            logging.error(f"Error response from typebot_analysis: {response}")
            return response

        # If it's a successful response, it should be a Response object
        response_data = response.get_json()
        logging.info(f"Response data from typebot_analysis: {json.dumps(response_data, indent=2)}")

        # Ensure required fields are in the response
        if response_data and 'data' in response_data:
            if 'category_scores' not in response_data['data']:
                response_data['data']['category_scores'] = {}
            
            response_data['data']['er_info'] = er_info

        # Return the modified response
        return jsonify(response_data), 200

    except Exception as e:
        logging.error(f"Error analyzing trade: {str(e)}", exc_info=True)
        return jsonify({"error": "An error occurred while analyzing the trade"}), 500


@ai_bp.route('/check_trades', methods=['GET'])
def check_trades():
    try:
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        c.execute("SELECT * FROM high_score_trades ORDER BY score DESC LIMIT 20")
        trades = c.fetchall()
        conn.close()
        
        if not trades:
            return jsonify({"message": "No trades found in the database"}), 404
        
        columns = ['id', 'ticker', 'expiration_date', 'side', 'short_strike', 'long_strike', 'score', 'pop', 'created_at', 'is_expired']
        formatted_trades = [dict(zip(columns, trade)) for trade in trades]
        
        return jsonify(formatted_trades), 200
    except Exception as e:
        current_app.logger.error(f"Error checking trades: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500

@ai_bp.route('/check_database', methods=['GET'])
def check_database():
    try:
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        
        # Check if the table exists
        c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='high_score_trades'")
        table_exists = c.fetchone() is not None
        
        if table_exists:
            # Get the table schema
            c.execute("PRAGMA table_info(high_score_trades)")
            schema = c.fetchall()
            
            # Count the number of rows
            c.execute("SELECT COUNT(*) FROM high_score_trades")
            row_count = c.fetchone()[0]
            
            conn.close()
            
            return jsonify({
                "table_exists": True,
                "schema": schema,
                "row_count": row_count
            })
        else:
            conn.close()
            return jsonify({
                "table_exists": False
            })
    except Exception as e:
        current_app.logger.error(f"Error checking database: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500

@ai_bp.route('/remove_trade/<ticker>', methods=['DELETE'])
def remove_trade(ticker):
    try:
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        
        # Delete the trade with the specified ticker
        c.execute("DELETE FROM high_score_trades WHERE ticker = ?", (ticker,))
        
        # Commit the changes and close the connection
        conn.commit()
        conn.close()
        
        if c.rowcount > 0:
            return jsonify({"message": f"Trade for {ticker} successfully removed"}), 200
        else:
            return jsonify({"message": f"No trade found for {ticker}"}), 404
    
    except Exception as e:
        logging.error(f"Error removing trade: {str(e)}", exc_info=True)
        return jsonify({"error": f"An error occurred while removing the trade: {str(e)}"}), 500

@ai_bp.route('/get_upcoming_earnings/<period>', methods=['GET'])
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
        logging.info(f"Today's date: {today}")
        logging.info(f"Start date: {start_date}")
        logging.info(f"End date: {end_date}")

        earnings_data = get_tickers_with_upcoming_earnings_for_period(start_date, end_date)

        # Format the earnings data
        formatted_earnings = ["Go Back"]  # Add "Go Back" option
        for ticker, date_str, report_time in earnings_data:
            er_date = datetime.strptime(date_str, "%Y-%m-%d").date()
            er_time = "BMO" if report_time == "before open" else "AMC"
            if er_date > today or (er_date == today and
                                   ((er_time == "AMC") or
                                    (er_time == "BMO" and now.time() < time(9, 30)))):
                formatted_earnings.append((er_date, er_time, f"{ticker} - {er_date.strftime('%m/%d')} {er_time}"))

        # Sort the formatted earnings chronologically and by report time (BMO before AMC)
        formatted_earnings[1:] = sorted(formatted_earnings[1:],
                                        key=lambda x: (x[0], x[1] != "BMO"))

        # Remove the date and time tuple, keeping only the formatted string
        formatted_earnings = ["Go Back"] + [item[2] for item in formatted_earnings[1:]]

        logging.info(f"Returning {len(formatted_earnings) - 1} tickers with upcoming earnings for {period}")
        logging.info(f"First 5 tickers: {formatted_earnings[1:6]}")

        # Format the list exactly as specified
        formatted_output = json.dumps(formatted_earnings, indent=2)
        formatted_output = "[\n" + formatted_output[1:-1] + "\n]"

        # Return a custom response with the formatted output
        return Response(formatted_output, mimetype='application/json')

    except Exception as e:
        logging.error(f"Error in get_upcoming_earnings route: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500
