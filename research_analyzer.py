import os
import logging
from datetime import datetime, timedelta
import pytz
import random
import string
import json
import time
import sqlite3
from tabulate import tabulate
from dateutil.parser import parse
from services.earnings_data import get_tickers_with_upcoming_earnings_for_period, get_next_earnings_for_ticker
from services.market_data import fetch_stock_price, fetch_options_chain
from services.options_calculator import recalculate_trade
from test_ai import analyze_trade, init_s3_client
from services.indicators import fetch_and_calculate_indicators
from config import Config
from services.ai import fetch_stocktwits_trending_tickers
from routes.ai_routes import get_top_trades
from flask import current_app
from app import create_app
from dateutil.parser import parse

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

PROJECT_ROOT = '/options'
DB_NAME = Config.EARNINGS_DB_PATH
s3_client = init_s3_client()

def run_research_and_analyze(analyze_all=False, num_top_trades=3, option_type='both', min_pop=90, max_pop=None, 
                           min_ror=3, max_ror=50, min_ev=-0.05, min_score=8, use_er_tickers=True, 
                           exclude_recent_er=False, use_trending_tickers=False, use_leaderboard_tickers=False, 
                           manual_tickers=None, specific_expiration=None, skip_ai_analysis=False, 
                           include_all_trades=False, show_all_columns=False, exclude=None):
    analysis_start_time = time.time()
    results_folder = os.path.join(PROJECT_ROOT, 'results')
    os.makedirs(results_folder, exist_ok=True)

    # Generate a random 16-character alphanumeric string
    random_str = ''.join(random.choices(string.ascii_letters + string.digits, k=16))

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"trade_analysis_{timestamp}_{random_str}.txt"
    filepath = os.path.join(results_folder, filename)
    print(f"Results will be saved to: {filepath}")

    exclude_tickers = exclude if exclude else []

    def get_market_cap(ticker):
        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()
        c.execute("SELECT market_cap FROM company_safety_scores WHERE ticker = ?", (ticker,))
        result = c.fetchone()
        conn.close()
        return result[0] if result else 'N/A'

    # Check if we're in an application context
    try:
        current_app.name
    except RuntimeError:
        # If not, create an application context
        app = create_app('development')  # or 'production' depending on your setup
        ctx = app.app_context()
        ctx.push()
    else:
        ctx = None

    try:
        from services.earnings_data import get_tickers_with_upcoming_earnings_for_period
        from services.ai import fetch_stocktwits_trending_tickers
        
        tickers = []
        
        if use_er_tickers:
            est = pytz.timezone('US/Eastern')
            now = datetime.now(est)
            this_friday = now + timedelta((4 - now.weekday() + 7) % 7)
            next_friday = this_friday + timedelta(days=7)
            
            # Set start_time to now
            start_time = now
            
            end_time = datetime.combine(next_friday, datetime.max.time()).replace(tzinfo=est)
            
            earnings_data = get_tickers_with_upcoming_earnings_for_period(start_time, end_time)
            
            # Filter out tickers that have already reported
            filtered_earnings_data = []
            for ticker, er_date, er_time in earnings_data:
                try:
                    er_date = parse(er_date).date()
                    if er_date > now.date() or (er_date == now.date() and er_time.lower() in ['after close', 'amc', 'pm']):
                        filtered_earnings_data.append((ticker, er_date, er_time))
                except ValueError:
                    print(f"Warning: Could not parse date for {ticker}: {er_date}")
            
            tickers.extend([ticker for ticker, _, _ in filtered_earnings_data])
        
        if use_trending_tickers:
            trending_tickers = fetch_stocktwits_trending_tickers(30)
            tickers.extend([ticker for ticker in trending_tickers if not ticker.endswith('.X')])
        
        if use_leaderboard_tickers:
            leaderboard_tickers = extract_tickers_from_leaderboard()
            tickers.extend(leaderboard_tickers)
        
        if manual_tickers:
            # Process tickers: ensure they're a list, strip whitespace, convert to uppercase
            if isinstance(manual_tickers, str):
                manual_tickers = [ticker.strip().upper() for ticker in re.split(r'[,\s]+', manual_tickers) if ticker.strip()]
            else:
                manual_tickers = [ticker.strip().upper() for ticker in manual_tickers if ticker.strip()]
            tickers.extend(manual_tickers)
        
       # After gathering tickers from all sources
        tickers = list(set(tickers))  # Remove duplicates
    
        # Exclude specified tickers if provided
        if exclude_tickers:
            original_count = len(tickers)
            tickers = [ticker for ticker in tickers if ticker not in exclude_tickers]
            print(f"Excluded {original_count - len(tickers)} tickers: {exclude_tickers}")

        print(f"Total tickers after filtering: {len(tickers)}")

        if exclude_recent_er:
            filtered_tickers = []
            for ticker in tickers:
                next_er_date, next_er_time, time_until_er = fetch_next_earnings(ticker)
                print(f"Debug: fetch_next_earnings returned: {next_er_date}, {next_er_time}, {time_until_er} for {ticker}")
                
                if next_er_date:
                    if time_until_er == "Recent":
                        print(f"Excluding {ticker} as it has reported recently on {next_er_date}")
                    else:
                        filtered_tickers.append(ticker)
                        print(f"Including {ticker}. Next ER: {next_er_date} - {next_er_time}")
                else:
                    print(f"No earnings data for {ticker}. Including it.")
                    filtered_tickers.append(ticker)
            
            tickers = filtered_tickers
            print(f"After excluding recent earnings reporters: {len(tickers)} tickers")

        print(f"Analyzing {len(tickers)} tickers")

        from routes.research import fetch_all_options_data

        all_results = []
        analysis_time = datetime.now()

        expiration_dates = None

        if specific_expiration:
            expiration_dates = get_fridays_in_range(specific_expiration)
            if not expiration_dates:
                print("No valid Friday expiration dates found in the specified range. Using default dates.")
                expiration_dates = None

        if not expiration_dates:
            # Use this week's and next week's Friday as default
            this_friday = get_next_friday()
            next_friday = this_friday + timedelta(days=7)
            expiration_dates = [this_friday.strftime('%Y-%m-%d'), next_friday.strftime('%Y-%m-%d')]

        print(f"Expiration dates to be checked: {expiration_dates}")

        for expiration_date in expiration_dates:
            print(f"Fetching options data for expiration date: {expiration_date}")

            # Process all tickers for this expiration date
            options_data, trades_considered = fetch_all_options_data(
                tickers,
                expiration_date,
                option_type,
                min_pop,
                max_pop,
                min_ror,
                max_ror,
                min_ev,
                min_score
            )
            all_results.extend(options_data)
            print(f"Found {len(options_data)} potential trades out of {trades_considered} considered for {expiration_date}")

        # After processing all expiration dates and before writing to the file
        print(f"\nTotal potential trades found: {len(all_results)}")

        if not all_results:
            print("No trades meet the specified criteria. Try adjusting your parameters.")
            return

        # Replace the existing filtering logic with this:
        if include_all_trades:
            top_trades = all_results
            omitted_trades = []
        else:
            top_trades, omitted_trades = filter_top_trades(all_results, num_top_trades)

        # Filter omitted trades to only include those with matching ticker and side from top trades
        top_trade_keys = set((trade['ticker'], trade['side']) for trade in top_trades)
        omitted_trades = [trade for trade in all_results[num_top_trades:] 
                        if (trade['ticker'], trade['side']) in top_trade_keys]

        # Prepare table data
        table_data = []
        if show_all_columns:
            headers = ["Ticker", "Side", "Short", "Long", "Stock $", "Exp", "Analysis", "Emoji", "Score", "IV", "Next ER", "ROR-B", "ROR-M", "ROR-A", "POP", "EV-B", "EV-M", "EV-A", "Mid Cr", "Min Cr", "Max Cr", "Max Pain", "RSI", "Supertrend", "MCap"]
        else:
            headers = ["Ticker", "Side", "Short", "Long", "Stock $", "Exp", "Analysis", "Emoji", "Score", "IV", "Next ER", "ROR-B", "ROR-A", "POP", "EV-A", "Max Cr", "Max Pain", "RSI", "Supertrend", "MCap"]

        # ... rest of code here ...

        recalculated_trades = []

        for trade in top_trades:
            # Fetch current stock price and options chain
            # With these lines:
            if isinstance(trade['ticker'], list):
                stock_prices = {}
                for ticker in trade['ticker']:
                    price, _ = fetch_stock_price(ticker)
                    stock_prices[ticker] = price
                stock_price = stock_prices
            else:
                stock_price, _ = fetch_stock_price(trade['ticker'])
            options_result = fetch_options_chain(trade['ticker'], trade['expiration_date'], use_cached=True)
            
            if options_result and len(options_result) >= 2:
                options_chain, _ = options_result[:2]
            else:
                print(f"Error: Unable to fetch options chain for {trade['ticker']}")
                continue
            
            # Fetch next earnings date
            next_er = get_next_earnings_for_ticker(trade['ticker'])
            next_er_date = parse_er_date(next_er)
            
            # Recalculate trade to get updated metrics
            recalculated_trade = recalculate_trade(trade, stock_price, stock_price, options_chain)
            
            # Fetch RSI and Supertrend
            try:
                trend, rsi, _ = fetch_and_calculate_indicators(trade['ticker'])
            except Exception as e:
                print(f"Warning: fetch_and_calculate_indicators not available for {trade['ticker']}: {str(e)}")
                trend, rsi = 'N/A', 'N/A'
            
            market_cap = format_market_cap(get_market_cap(trade['ticker']))
            
            expiration_date = datetime.strptime(trade['expiration_date'], '%Y-%m-%d').strftime('%-m/%-d')
            
            if skip_ai_analysis:
                analysis_score = 'N/A'
                emoji_rec = 'N/A'
            else:
                analysis_result = analyze_trade(recalculated_trade, s3_client)
                analysis_score = analysis_result.get('data', {}).get('confidence_score', 'N/A')
                if analysis_score == 'N/A':
                    analysis_score = analysis_result.get('data', {}).get('analysis_data', {}).get('Analysis Score', 'N/A')
                
                emoji_rec = analysis_result.get('data', {}).get('emoji_recommendation', 'N/A')
                if emoji_rec == '👍':
                    emoji_rec = '✅'
                elif emoji_rec == '👎':
                    emoji_rec = '❌'
            
            recalculated_trades.append({
                'ticker': trade['ticker'],
                'side': trade['side'],
                'short_strike': trade['short_strike'],
                'long_strike': trade['long_strike'],
                'stock_price': stock_price,
                'expiration_date': expiration_date,
                'analysis_score': analysis_score,
                'emoji_rec': emoji_rec,
                'composite_score': float(recalculated_trade.get('composite_score', 0)),
                'implied_volatility': recalculated_trade.get('implied_volatility', '0'),
                'next_er': next_er,
                'ror': recalculated_trade.get('ror', 'N/A'),
                'ror2': recalculated_trade.get('ror2', 'N/A'),
                'ror3': recalculated_trade.get('ror3', 'N/A'),
                'pop': recalculated_trade.get('pop', 'N/A'),
                'ev': recalculated_trade.get('ev', 'N/A'),
                'ev2': recalculated_trade.get('ev2', 'N/A'),
                'ev3': recalculated_trade.get('ev3', 'N/A'),
                'current_mid': recalculated_trade.get('current_mid', 'N/A'),
                'min_credit': recalculated_trade.get('min_credit', 'N/A'),
                'max_credit': recalculated_trade.get('max_credit', 'N/A'),
                'max_pain_strike': recalculated_trade.get('max_pain_strike', 'N/A'),
                'rsi': rsi,
                'trend': trend,
                'market_cap': market_cap
            })
        recalculated_trades.sort(key=lambda x: x['composite_score'], reverse=True)

        table_data = []
        for trade in recalculated_trades:
            if show_all_columns:
                table_data.append([
                    trade['ticker'],
                    trade['side'],
                    trade['short_strike'],
                    trade['long_strike'],
                    f"${trade['stock_price']:.2f}",
                    trade['expiration_date'],
                    trade['analysis_score'],
                    trade['emoji_rec'],
                    f"{round(trade['composite_score'])}",
                    f"{float(trade['implied_volatility'].rstrip('%')):.0f}%",
                    trade['next_er'],
                    trade['ror'],
                    trade['ror2'],
                    trade['ror3'],
                    trade['pop'],
                    trade['ev'],
                    trade['ev2'],
                    trade['ev3'],
                    trade['current_mid'],
                    trade['min_credit'],
                    trade['max_credit'],
                    trade['max_pain_strike'],
                    f"{trade['rsi']:.2f}" if isinstance(trade['rsi'], (int, float)) else 'N/A',
                    trade['trend'],
                    trade['market_cap']
                ])
            else:
                table_data.append([
                    trade['ticker'],
                    trade['side'],
                    trade['short_strike'],
                    trade['long_strike'],
                    f"${trade['stock_price']:.2f}",
                    trade['expiration_date'],
                    trade['analysis_score'],
                    trade['emoji_rec'],
                    f"{round(trade['composite_score'])}",
                    f"{float(trade['implied_volatility'].rstrip('%')):.0f}%",
                    trade['next_er'],
                    trade['ror'],
                    trade['ror3'],
                    trade['pop'],
                    trade['ev3'],
                    trade['max_credit'],
                    trade['max_pain_strike'],
                    f"{trade['rsi']:.2f}" if isinstance(trade['rsi'], (int, float)) else 'N/A',
                    trade['trend'],
                    trade['market_cap']
                ])
            print(f"{trade['ticker']} - {trade['side']} - Short: {trade['short_strike']}, Long: {trade['long_strike']} - Score: {recalculated_trade.get('composite_score', 0):.2f} - Next ER: {next_er}")

        with open(filepath, 'w') as f:
            f.write("REPRODUCE THIS RUN WITH:\n")
            f.write("=" * 180 + "\n")
            cmd_parts = [
                f"--limit {num_top_trades}",
                f"--side {option_type}",
                f"--min_pop {min_pop}",
                f"--min_ror {min_ror}",
                f"--max_ror {max_ror}",
                f"--min_ev {min_ev}",
                f"--min_score {min_score}",
                "--er" if use_er_tickers else "",
                "--trending" if use_trending_tickers else "",
                "--leaderboard" if use_leaderboard_tickers else "",
                "--exclude" if exclude_recent_er else "",
                f"--exp '{specific_expiration}'" if specific_expiration else "",
                "--ai" if not skip_ai_analysis else "",
                "--all" if include_all_trades else "",
                "--all_columns" if show_all_columns else "",
                f"--ex {' '.join(exclude_tickers)}" if exclude_tickers else "",
                f"--manual_tickers {' '.join(manual_tickers)}" if manual_tickers else ""
            ]
            f.write(" ".join([p for p in cmd_parts if p]) + "\n\n")

            # Write the parameters used for this run
            f.write("TRADE ANALYSIS PARAMETERS\n")
            f.write("=" * 180 + "\n")
            f.write(f"Analysis run on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            analysis_end_time = time.time()
            print(f"Debug: analysis_end_time type: {type(analysis_end_time)}, value: {analysis_end_time}")
            print(f"Debug: analysis_start_time type: {type(analysis_start_time)}, value: {analysis_start_time}")

            try:
                analysis_duration = analysis_end_time - analysis_start_time
                duration_str = f"{analysis_duration:.2f} seconds"
            except Exception as e:
                print(f"Error calculating analysis duration: {e}")
                duration_str = "Unable to calculate"

            f.write(f"\n\nTotal analysis time: {duration_str}\n")
            f.write(f"\nMax results: {num_top_trades}\n")
            f.write(f"Option type: {option_type}\n")
            f.write(f"Min POP: {min_pop}\n")
            f.write(f"Max POP: {max_pop}\n")
            f.write(f"Min ROR: {min_ror}\n")
            f.write(f"Max ROR: {max_ror}\n")
            f.write(f"Min EV: {min_ev}\n")
            f.write(f"Min Score: {min_score}\n")
            f.write(f"Use ER tickers: {use_er_tickers}\n")
            f.write(f"Use trending tickers: {use_trending_tickers}\n")
            f.write(f"Manual tickers: {manual_tickers}\n")
            f.write(f"Specific expiration: {specific_expiration}\n")
            f.write(f"Skip AI analysis: {skip_ai_analysis}\n")
            f.write(f"Include all trades: {include_all_trades}\n\n")
            f.write(f"Excluded tickers: {', '.join(exclude_tickers) if exclude_tickers else 'None'}\n\n")
            # Enhanced results summary
            f.write(f"\nResearch completed. Analyzed {len(tickers)} tickers and found {len(all_results)} potential trades meeting criteria.\n")
            f.write(f"After filtering for best trade per ticker/side combination, {len(top_trades)} unique trades made it to the top trades table.\n")
            f.write(f"An additional {len(omitted_trades)} alternative strike combinations were found for these tickers.\n\n")


            # Write the table
            f.write(tabulate(table_data, headers=headers, tablefmt="grid"))
            f.write("\n\n")

            # Handle omitted trades section based on include_all_trades flag
            if not include_all_trades and omitted_trades:
                f.write("OMITTED TRADES (Alternative Strike Combinations)\n")
                f.write("=" * 180 + "\n")

                omitted_headers = ["Ticker", "Side", "Short", "Long", "Exp", "Score", "ROR-B", "POP", "EV-B"]
                omitted_data = []

                for trade in omitted_trades:
                    expiration_date = datetime.strptime(trade['expiration_date'], '%Y-%m-%d').strftime('%-m/%-d')
                    omitted_data.append([
                        trade['ticker'],
                        trade['side'],
                        trade['short_strike'],
                        trade['long_strike'],
                        expiration_date,
                        f"{round(float(trade.get('composite_score', 0)))}",  # Score (rounded)
                        trade.get('ror', 'N/A'),  # ROR-B
                        trade.get('pop', 'N/A'),
                        trade.get('ev', 'N/A')  # EV-B
                    ])

                f.write(tabulate(omitted_data, headers=omitted_headers, tablefmt="grid"))
                f.write(f"\n\nTotal alternative trade combinations: {len(omitted_trades)}")
            else:
                f.write("\nNo omitted trades (all trades included in main table)")

            if not skip_ai_analysis:
                # Detailed analysis section
                f.write("\n\nDETAILED ANALYSIS\n")
                f.write("=" * 140 + "\n")
                
                for idx, trade in enumerate(top_trades, 1):
                    f.write(f"\nTRADE #{idx}: {trade['ticker']} {trade['side']}\n")
                    f.write("-" * 40 + "\n")
                    
                    # Trade details
                    f.write("TRADE DETAILS:\n")
                    trade_details = [[key, value] for key, value in trade.items()]
                    f.write(tabulate(trade_details, tablefmt="grid"))
                    f.write("\n")
                    
                    # Analysis results
                    f.write("\nANALYSIS SUMMARY:\n")
                    analysis_result = analyze_trade(trade, s3_client)
                    if isinstance(analysis_result, dict):
                        for key, value in analysis_result.items():
                            f.write(f"{key}:\n")
                            if isinstance(value, dict):
                                for sub_key, sub_value in value.items():
                                    f.write(f"  {sub_key}: {sub_value}\n")
                            else:
                                f.write(f"  {value}\n")
                        f.write("\n" + "=" * 60 + "\n")
        
        print(f"Top {num_top_trades} trade analyses have been written to {filepath}")
        base_url = Config.BASE_URL  # Assuming you have this in your Config
        relative_path = os.path.relpath(filepath, PROJECT_ROOT)
        file_url = f"{base_url}/analyzer/{relative_path}"
        print(f"Access the results at: {file_url}")
        print(f"Total analysis time: {analysis_duration:.2f} seconds")
        return len(all_results), file_url

    finally:
        if ctx:
            ctx.pop()

def parse_er_date(er_date_str):
    if er_date_str is None:
        return None
    if ' - ' in er_date_str:
        date_part, _ = er_date_str.split(' - ')
        try:
            # Assuming the format is 'MM/DD - BMO/AMC'
            month, day = map(int, date_part.split('/'))
            current_year = datetime.now().year
            return datetime(current_year, month, day).date()
        except ValueError:
            print(f"Unable to parse earnings date: {er_date_str}")
            return None
    else:
        try:
            return parse(er_date_str).date()
        except ValueError:
            print(f"Unable to parse earnings date: {er_date_str}")
            return None

def has_reported_recently(ticker):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    one_week_ago = (datetime.now() - timedelta(days=7)).strftime('%Y-%m-%d')
    c.execute("""
        SELECT earnings_date FROM earnings 
        WHERE ticker = ? AND earnings_date >= ? AND earnings_date <= date('now')
        ORDER BY earnings_date DESC LIMIT 1
    """, (ticker, one_week_ago))
    result = c.fetchone()
    conn.close()
    
    if result:
        er_date = parse_er_date(result[0])
        return er_date is not None and er_date <= datetime.now().date()
    return False

def filter_top_trades(all_options_data, num_top_trades):
    # Store the best trade for each unique (ticker, side) combination
    best_trades = {}
    
    for trade in all_options_data:
        key = (trade['ticker'], trade['side'])
        current_score = float(trade.get('composite_score', 0))
        
        if key not in best_trades or current_score > float(best_trades[key].get('composite_score', 0)):
            best_trades[key] = trade
    
    # Convert to a list and sort by composite_score (DESCENDING)
    filtered_trades = list(best_trades.values())
    filtered_trades.sort(key=lambda x: float(x.get('composite_score', 0)), reverse=True)
    
    # Get the top trades up to num_top_trades limit
    top_trades = filtered_trades[:num_top_trades]
    
    # Include all alternative trades in omitted_trades if they match top_trades ticker and side
    top_ticker_keys = set((trade['ticker'], trade['side']) for trade in top_trades)
    omitted_trades = [
        trade for trade in all_options_data 
        if (trade['ticker'], trade['side']) in top_ticker_keys and trade not in top_trades
    ]
    
    # Sort omitted_trades by composite_score (DESCENDING)
    omitted_trades.sort(key=lambda x: float(x.get('composite_score', 0)), reverse=True)
    
    return top_trades, omitted_trades

def get_er_time(ticker):
    # Query the database or API to get the ER time
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT report_time FROM earnings WHERE ticker = ? AND earnings_date >= date('now') ORDER BY earnings_date ASC LIMIT 1", (ticker,))
    result = c.fetchone()
    conn.close()

    if result:
        report_time = result[0]
        if 'before' in report_time.lower():
            return 'AM'
        elif 'after' in report_time.lower():
            return 'PM'
    return 'N/A'  # If no data found or time is unclear

def format_market_cap(market_cap):
    if market_cap == 'N/A' or market_cap is None:
        return 'N/A'
    try:
        market_cap = float(market_cap)
    except ValueError:
        return 'N/A'
    if market_cap >= 1e12:  # Trillion
        return f"${market_cap/1e12:.0f}t"
    elif market_cap >= 1e9:  # Billion
        return f"${market_cap/1e9:.0f}b"
    elif market_cap >= 1e6:  # Million
        return f"${market_cap/1e6:.0f}m"
    else:
        return f"${market_cap:.0f}"

def extract_tickers_from_leaderboard():
    with current_app.app_context():
        trades = get_top_trades()
    tickers = [trade['ticker'] for trade in trades if trade != "Go Back"]
    return list(set(tickers))  # Remove duplicates

def get_next_friday():
    today = datetime.now()
    days_ahead = 4 - today.weekday()  # 4 is Friday (0 is Monday)
    if days_ahead <= 0:  # Target day already happened this week
        days_ahead += 7
    return today + timedelta(days=days_ahead)

def serve_results():
    results_folder = os.path.join(os.getenv('PROJECT_ROOT'), 'results')
    port = int(os.environ.get('PORT', 5001))
    base_url = os.getenv('BASE_URL')
    return results_folder, port, base_url

def get_fridays_in_range(date_range):
    if not date_range or date_range.lower() == 'false':
        return None

    if ':' in date_range:
        start_date_str, end_date_str = date_range.split(':')
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
    else:
        # If it's a single date, use it as both start and end
        start_date = end_date = datetime.strptime(date_range, '%Y-%m-%d').date()

    fridays = []
    current_date = start_date
    while current_date <= end_date:
        if current_date.weekday() == 4:  # Friday is 4 in Python's weekday() (Monday is 0)
            fridays.append(current_date.strftime('%Y-%m-%d'))
        current_date += timedelta(days=1)

    return fridays if fridays else None