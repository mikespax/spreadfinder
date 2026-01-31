# routes/covered_calls.py

from flask import Blueprint, request, jsonify, current_app, render_template
from services.covered_calls import calculate_covered_call_opportunities
from werkzeug.exceptions import BadRequest
from datetime import datetime, timedelta
import pytz
import requests

# Define the blueprint
covered_calls_bp = Blueprint('covered_calls_blueprint', __name__)

@covered_calls_bp.route('/', methods=['GET', 'POST'])
def covered_calls():
    if request.method == 'GET':
        # Calculate the date of the upcoming Friday
        today = datetime.now()
        days_until_friday = (4 - today.weekday() + 7) % 7
        if days_until_friday == 0:  # If today is Friday, move to the next Friday
            days_until_friday = 7
        upcoming_friday = today + timedelta(days=days_until_friday)
        default_expiration_date = upcoming_friday.strftime('%Y-%m-%d')
        
        return render_template('covered_calls.html', default_expiration_date=default_expiration_date)
    
    elif request.method == 'POST':
        try:
            data = request.json
            if not data:
                raise BadRequest("No input data provided")

            required_fields = ['tickers', 'expiration_date', 'min_ror', 'min_pop', 'trades_per_ticker']
            for field in required_fields:
                if field not in data:
                    raise BadRequest(f"Missing required field: {field}")

            tickers = data['tickers']
            expiration_date = data['expiration_date']
            min_ror = float(data['min_ror'])
            min_pop = float(data['min_pop'])
            trades_per_ticker = int(data['trades_per_ticker'])

            current_app.logger.info(f"Calculating covered call opportunities for {len(tickers)} tickers")
            use_margin_rate = data.get('use_margin_rate', True)
            opportunities, total_trades, filtered_reasons_summary, error_tickers, total_excluded_profit = calculate_covered_call_opportunities(
                tickers, 
                expiration_date, 
                min_ror=min_ror, 
                min_pop=min_pop,
                moneyness='ITM',
                trades_per_ticker=trades_per_ticker,
                max_ror=None,
                min_ev=None,
                max_iv=None,
                min_safety_score=None,
                min_market_cap=None,
                use_margin_rate=use_margin_rate
            )

            return jsonify({
                'opportunities': opportunities,
                'total_trades': total_trades,
                'filtered_reasons': filtered_reasons_summary,
                'error_tickers': error_tickers,
                'total_excluded_profit': total_excluded_profit
            })

        except BadRequest as e:
            current_app.logger.warning(f"Bad request: {str(e)}")
            return jsonify({"error": str(e)}), 400
        except Exception as e:
            current_app.logger.error(f"Unexpected error: {str(e)}", exc_info=True)
            return jsonify({"error": "An unexpected error occurred"}), 500

@covered_calls_bp.route('/fetch_earnings_tickers', methods=['GET'])
def fetch_earnings_tickers():
    current_app.logger.info(f"Received request for upcoming earnings tickers.")
    period = request.args.get('period', 'this_week')
    
    if period not in ['this_week', 'next_week']:
        return jsonify({"error": "Invalid period specified"}), 400

    url = f"http://29387y492.spreadfinder.com/ai/get_upcoming_earnings/{period}"
    
    try:
        response = requests.get(url)
        response.raise_for_status()
        data = response.json()
        
        # Remove "Go Back" from the list and extract only the ticker symbols
        tickers = [item.split(' - ')[0] for item in data if item != "Go Back"]
        
        current_app.logger.info(f"Returning {len(tickers)} tickers")
        return jsonify(tickers)
    except requests.RequestException as e:
        current_app.logger.error(f"Error fetching upcoming earnings: {str(e)}", exc_info=True)
        return jsonify({"error": f"Failed to fetch data: {str(e)}"}), 500

@covered_calls_bp.route('/get_trending_tickers', methods=['GET'])
def get_trending_tickers():
    try:
        url = f"http://29387y492.spreadfinder.com/ai/get_trending_tickers"
        response = requests.get(url)
        response.raise_for_status()
        data = response.json()
        
        # Format the data for the frontend
        formatted_data = data if isinstance(data, list) else []
        
        return jsonify(formatted_data)
    except Exception as e:
        current_app.logger.error(f"Error fetching trending tickers: {str(e)}")
        return jsonify({"error": str(e)}), 500
