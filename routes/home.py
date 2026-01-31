from flask import Blueprint, render_template, g
from services.watchlist_service import get_watchlist_count
from utils.market_utils import get_market_status_and_time, get_api_usage

home_bp = Blueprint('home', __name__)

@home_bp.route('/')
def home():
    try:
        watchlist_count = get_watchlist_count()
        market_status, time_diff, status_text = get_market_status_and_time()
        tokens_remaining, reset_time, total_tokens = get_api_usage()

        g.common_data = {
            'market_status': market_status,
            'time_diff': time_diff,
            'status_text': status_text,
            'tokens_remaining': tokens_remaining,
            'reset_time': reset_time,
            'total_tokens': total_tokens  # Add this line
        }

        
        return render_template('home.html',
                               watchlist_count=watchlist_count,
                               **g.common_data)
    except Exception as e:
        print(f"Error in home route: {str(e)}")
        return "An error occurred", 500
