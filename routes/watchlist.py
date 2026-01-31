from flask import Blueprint, render_template, request, jsonify, g, current_app, Response
import json
from services.market_data import fetch_stock_price, fetch_options_chain
from services.options_calculator import recalculate_trade
from utils.market_utils import update_api_usage, get_market_status_and_time, get_api_usage
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import pytz
import os
import time
from collections import defaultdict
from utils.cache import local_cache
from services.indicators import fetch_and_calculate_indicators
from utils.common import update_common_data
from services.safety_score import calculate_safety_score
import random
from services.watchlist_service import (
    get_watchlist_items, add_to_watchlist, remove_from_watchlist, 
    clear_watchlist, get_watchlist_count, update_csv_file,
    get_active_trades, get_trade_by_id, get_random_trade
)



watchlist_bp = Blueprint('watchlist', __name__)
incomplete_data_tickers = []


@watchlist_bp.route('/save_watchlist_cache', methods=['POST'])
def save_watchlist_cache():
    data = request.json
    with open('watchlist_cache.json', 'w') as f:
        json.dump(data, f)
    return jsonify({"status": "success"})

@watchlist_bp.route('/watchlist', methods=['GET', 'POST'])
def watchlist():
    update_common_data()
    watchlist_items = get_watchlist_items()
    initial_count = len(watchlist_items)
    watchlist_items.sort(key=lambda x: x['composite_score'] if x['composite_score'] is not None else float('-inf'), reverse=True)

    # Load cached data
    cached_data = load_cached_watchlist_data()
    if cached_data:
        for item in watchlist_items:
            cached_item = next((x for x in cached_data if x['id'] == item['id']), None)
            if cached_item:
                item.update(cached_item)

    return render_template('watchlist.html', 
                           watchlist=watchlist_items,
                           initial_count=initial_count,
                           **g.common_data)  

def load_cached_watchlist_data():
    try:
        with open('watchlist_cache.json', 'r') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


@watchlist_bp.route('/add_to_watchlist', methods=['POST'])
def add_to_watchlist_route():
    try:
        item_data = request.json
        new_item, message = add_to_watchlist(item_data)
        if new_item:
            watchlist_count = get_watchlist_count()
            return jsonify({"status": "success", "id": new_item.id, "watchlist_count": watchlist_count, "message": message})
        else:
            return jsonify({"status": "failure", "message": message}), 400
    except Exception as e:
        current_app.logger.error(f"Error adding to watchlist: {e}")
        return jsonify({"status": "error", "message": "An error occurred while adding to watchlist"}), 500


@watchlist_bp.route('/remove_from_watchlist/<int:item_id>', methods=['POST'])
def remove_from_watchlist_route(item_id):
    try:
        success = remove_from_watchlist(item_id)
        if success:
            watchlist_count = get_watchlist_count()
            return jsonify({"status": "success", "watchlist_count": watchlist_count})
        else:
            return jsonify({"status": "failure", "message": "Item not found or could not be removed"}), 400
    except Exception as e:
        current_app.logger.error(f"Error removing from watchlist: {e}")
        return jsonify({"status": "error", "message": "An error occurred while removing from watchlist"}), 500

@watchlist_bp.route('/clear_watchlist', methods=['POST'])
def clear_watchlist_route():
    try:
        success = clear_watchlist()
        if success:
            return jsonify({"status": "success", "watchlist_count": 0})
        else:
            return jsonify({"status": "failure", "message": "Failed to clear watchlist"}), 400
    except Exception as e:
        current_app.logger.error(f"Error clearing watchlist: {e}")
        return jsonify({"status": "error", "message": "An error occurred while clearing watchlist"}), 500
    
@watchlist_bp.route('/fetch_cached_watchlist_data', methods=['POST'])
def fetch_cached_watchlist_data():
    try:
        watchlist_items = get_watchlist_items()
        updated_items = update_watchlist_items(watchlist_items, use_cached=True, force_refresh=False)
        
        # Sort items by score (descending order)
        updated_items.sort(key=lambda x: x['composite_score'] if x['composite_score'] is not None else float('-inf'), reverse=True)
        
        for item in updated_items:
            if item['composite_score'] is not None:
                item['composite_score'] = round(float(item['composite_score']), 1)
        
        #current_app.logger.info(f"Fetched cached data: {updated_items}")
        return jsonify(updated_items)
    except Exception as e:
        current_app.logger.error(f"Error fetching cached watchlist data: {e}")
        return jsonify({"status": "error", "message": "An error occurred while fetching cached data"}), 500

@watchlist_bp.route('/fetch_live_watchlist_data', methods=['POST'])
def fetch_live_watchlist_data():
    try:
        watchlist_items = get_watchlist_items()
        updated_items = update_watchlist_items(watchlist_items, use_cached=False, force_refresh=True)
        
        # Sort items by score (descending order)
        updated_items.sort(key=lambda x: x['composite_score'] if x['composite_score'] is not None else float('-inf'), reverse=True)
        
        for item in updated_items:
            if item['composite_score'] is not None:
                item['composite_score'] = round(float(item['composite_score']), 1)
        
        current_app.logger.info(f"Fetched live data: {updated_items}")
        return jsonify(updated_items)
    except Exception as e:
        current_app.logger.error(f"Error fetching live watchlist data: {e}")
        return jsonify({"status": "error", "message": "An error occurred while fetching live data"}), 500

def update_watchlist_items(watchlist_items, use_cached=True, force_refresh=False):
    items_by_ticker_exp = defaultdict(list)
    for item in watchlist_items:
        items_by_ticker_exp[(item['ticker'], item['expiration_date'])].append(item)
    
    updated_items = []
    calculated_indicators = {}
    stock_info_cache = {}
    options_chain_cache = {}
    safety_score_cache = {}

    for (ticker, expiration_date), items in items_by_ticker_exp.items():
        # Fetch stock price only once per ticker
        if ticker not in stock_info_cache:
            cache_key_stock = f"stock_price_{ticker}"
            if force_refresh:
                local_cache.delete(cache_key_stock)
            stock_info = local_cache.get(cache_key_stock) if use_cached and not force_refresh else None
            if stock_info is None:
                current_app.logger.info(f"Fetching stock price for {ticker}")
                stock_price, headers = fetch_stock_price(ticker, use_cached=False if force_refresh else use_cached)
                if stock_price is not None:
                    stock_info = (stock_price, stock_price) 
                    local_cache.set(cache_key_stock, stock_info)
                if headers:
                    update_api_usage(dict(headers))
            stock_info_cache[ticker] = stock_info
            current_app.logger.info(f"Stock info for {ticker}: {stock_info}")

        # Calculate indicators only once per ticker
        if ticker not in calculated_indicators or force_refresh:
            trend, rsi, latest_intraday_change = fetch_and_calculate_indicators(ticker, force_fresh=force_refresh)
            calculated_indicators[ticker] = {
                'trend': trend,
                'rsi': rsi,
                'latest_intraday_change': latest_intraday_change
            }
            current_app.logger.debug(f"Calculated indicators for {ticker}: Trend={trend}, RSI={rsi}, Daily Change={latest_intraday_change}%")

        # Fetch options chain only once per ticker-expiration combination
        cache_key_options = f"options_chain_{ticker}_{expiration_date}"
        if cache_key_options not in options_chain_cache:
            if force_refresh:
                local_cache.delete(cache_key_options)
            options_chain = local_cache.get(cache_key_options) if use_cached and not force_refresh else None
            if options_chain is None:
                current_app.logger.info(f"Fetching options chain for {ticker} expiring on {expiration_date}")
                options_chain, headers, _ = fetch_options_chain(ticker, expiration_date, use_cached=False if force_refresh else use_cached)
                if options_chain:
                    local_cache.set(cache_key_options, options_chain)
                if headers:
                    update_api_usage(dict(headers))
            options_chain_cache[cache_key_options] = options_chain
            current_app.logger.info(f"Options chain for {ticker}: {'Fetched' if options_chain else 'Not fetched'}")

        # Fetch safety score only once per ticker
        if ticker not in safety_score_cache:
            safety_data = calculate_safety_score(ticker)
            transformed_safety_score = safety_data['transformed_score'] if safety_data else 1.0
            safety_score_cache[ticker] = transformed_safety_score
            current_app.logger.info(f"Transformed safety score for {ticker}: {transformed_safety_score}")

        stock_info = stock_info_cache[ticker]
        options_chain = options_chain_cache[cache_key_options]
        transformed_safety_score = safety_score_cache[ticker]

        if stock_info is None or options_chain is None:
            for item in items:
                item['current_stock_price'] = 'N/A' if stock_info is None else f"${stock_info[0]:.2f}"
                item['current_stock_mid'] = 'N/A' if stock_info is None else f"${stock_info[1]:.2f}"
                updated_items.append(item)
        else:
            for item in items:
                try:
                    current_app.logger.info(f"Recalculating trade for {ticker}")
                    updated_item = recalculate_trade(item, stock_info[0], stock_info[1], options_chain)
                    
                    # Update composite score with transformed safety score
                    if updated_item['composite_score'] not in ['N/A', None]:
                        updated_item['composite_score'] = float(updated_item['composite_score']) * transformed_safety_score
                        updated_item['composite_score'] = round(updated_item['composite_score'], 1)
                    
                    # Add calculated indicators
                    updated_item['trend'] = calculated_indicators[ticker]['trend']
                    updated_item['rsi'] = calculated_indicators[ticker]['rsi']
                    updated_item['daily_change'] = calculated_indicators[ticker]['latest_intraday_change']
                    updated_items.append(updated_item)
                except Exception as e:
                    current_app.logger.error(f"Error updating item {ticker}: {e}", exc_info=True)
                    # If recalculation fails, update with available stock info
                    item['current_stock_price'] = f"${stock_info[0]:.2f}"
                    item['current_stock_mid'] = f"${stock_info[1]:.2f}"
                    updated_items.append(item)

    all_items = get_watchlist_items()
    update_csv_file(all_items)
    return updated_items

@watchlist_bp.route('/watchlist_updates')
def watchlist_updates():
    def event_stream():
        while True:
            if check_for_updates(): 
                yield "data: update\n\n"
            time.sleep(5) 

    return Response(event_stream(), content_type='text/event-stream')

UPDATE_FLAG_FILE = 'watchlist_update_flag.txt'

def set_update_flag():
    with open(UPDATE_FLAG_FILE, 'w') as f:
        f.write('update')

def check_for_updates():
    if os.path.exists(UPDATE_FLAG_FILE):
        os.remove(UPDATE_FLAG_FILE)
        return True
    return False

@watchlist_bp.route('/get_random_watchlist_trade', methods=['GET'])
def get_random_watchlist_trade_route():
    random_trade = get_random_trade()
    if random_trade:
        # Ensure min_credit and current_mid are included
        if 'min_credit' not in random_trade:
            random_trade['min_credit'] = random_trade.get('execution', 'N/A')
        if 'current_mid' not in random_trade:
            random_trade['current_mid'] = 'N/A'
        return jsonify(random_trade)
    return jsonify({"error": "No trades available"}), 404

@watchlist_bp.route('/get_trade_by_id/<int:trade_id>', methods=['GET'])
def get_trade_by_id_route(trade_id):
    trade = get_trade_by_id(trade_id)
    if trade:
        return jsonify(trade)
    return jsonify({"error": "Trade not found"}), 404

@watchlist_bp.route('/get_all_active_trades', methods=['GET'])
def get_all_active_trades_route():
    active_trades = get_active_trades()
    return jsonify(active_trades)

@watchlist_bp.route('/get_active_trade_ids', methods=['GET'])
def get_active_trade_ids():
    active_trades = get_active_trades()
    return jsonify([{'id': trade['id'], 'ticker': trade['ticker']} for trade in active_trades])
