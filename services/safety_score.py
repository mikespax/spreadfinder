import logging
import numpy as np
import pandas as pd
import sqlite3
from datetime import datetime, timedelta
import yfinance as yf
import json
import math
from finvizfinance.quote import finvizfinance
from services.ai import fetch_candles_for_ai
from services.earnings_data import DB_NAME
from services.market_data import fetch_historical_data, fetch_market_cap, fetch_beta, fetch_stock_price, fetch_stock_info, fetch_historical_data, fetch_next_earnings

def calculate_historical_volatility(candles, window=30):
    # Extract closing prices
    closes = np.array([candle['close'] for candle in candles])
    
    # Calculate daily returns
    returns = np.log(closes[1:] / closes[:-1])
    
    # Calculate rolling standard deviation
    volatility = np.std(returns[-window:]) * np.sqrt(252)  # Annualized
    
    return volatility

def add_market_cap_column():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute("ALTER TABLE company_safety_scores ADD COLUMN market_cap REAL")
        conn.commit()
        logging.info("Added market_cap column to company_safety_scores table")
    except sqlite3.OperationalError as e:
        if "duplicate column name" in str(e):
            logging.info("market_cap column already exists in company_safety_scores table")
        else:
            logging.error(f"Error adding market_cap column: {e}")
    finally:
        conn.close()

def update_market_cap_in_db():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM company_safety_scores")
    total_count = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM company_safety_scores WHERE market_cap IS NULL")
    null_count = c.fetchone()[0]
    logging.info(f"Total records: {total_count}")
    logging.info(f"Records with null market cap: {null_count}")

    c.execute("SELECT ticker FROM company_safety_scores WHERE market_cap IS NULL")
    tickers = [row[0] for row in c.fetchall()]
    
    updated_count = 0
    for ticker in tickers:
        stock_info = fetch_stock_info(ticker)
        if stock_info and 'market_cap' in stock_info:
            market_cap = stock_info['market_cap']
            c.execute("UPDATE company_safety_scores SET market_cap = ? WHERE ticker = ?", 
                      (market_cap, ticker))
            updated_count += 1
            logging.info(f"Updated market cap for {ticker}: {market_cap}")
        else:
            logging.warning(f"Could not fetch market cap for {ticker}")
    
    conn.commit()
    conn.close()
    logging.info(f"Updated market cap for {updated_count} out of {len(tickers)} tickers")
    return updated_count


def get_historical_volatility(ticker, days=30):
    ticker = ticker.upper()  # Convert ticker to uppercase
    end_date = datetime.now()
    start_date = end_date - timedelta(days=days)
    candle_data = fetch_candles_for_ai(ticker, end_date, resolution='1D', use_cached=True)
    if candle_data and 'candles' in candle_data:
        volatility = calculate_historical_volatility(candle_data['candles'])
        return volatility
    return None

def create_company_safety_scores_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS company_safety_scores
                 (ticker TEXT PRIMARY KEY,
                  overall_score REAL,
                  market_cap_score REAL,
                  volatility_score REAL,
                  volume_score REAL,
                  beta_score REAL,
                  institutional_ownership_score REAL,
                  last_updated TEXT,
                  used_averages TEXT,
                  transformed_score REAL,
                  market_cap REAL)''')
    conn.commit()
    conn.close()
    logging.info("Company safety scores table created or already exists")


def get_safety_score_debug(ticker):
    ticker = ticker.upper()  # Convert ticker to uppercase
    safety_data = calculate_safety_score(ticker)
    if safety_data is None:
        return {"message": f"Unable to calculate safety score for {ticker}. Insufficient data available.", "status": "warning"}
    
    def format_value(value, is_percentage=False, used_average=False):
        if value is None:
            return "Not Available"
        suffix = "% (avg)" if used_average else "%"
        if is_percentage:
            return f"{int(value)}{suffix}" if isinstance(value, (int, float)) else "Invalid Data"
        return f"{int(value):,}" if isinstance(value, (int, float)) else "Invalid Data"

    try:
        overall_score = safety_data['score']
        component_scores = safety_data['components']
        used_averages = safety_data.get('used_averages', {})
        warnings = safety_data.get('warnings', [])
        
        response = (
            f"Safety Score for {ticker}:\n"
            f"Overall Safety Score: {int(overall_score)}\n"
            f"Market Cap: {format_value(component_scores.get('market_cap'), True, used_averages.get('market_cap', False))}\n"
            f"Historical Volatility: {format_value(component_scores.get('volatility'), True, used_averages.get('volatility', False))}\n"
            f"Volume: {format_value(component_scores.get('volume'), True, used_averages.get('volume', False))}\n"
            f"Beta: {format_value(component_scores.get('beta'), True, used_averages.get('beta', False))}\n"
            f"Institutional Ownership: {format_value(component_scores.get('institutional_ownership'), True, used_averages.get('institutional_ownership', False))}\n"
            f"Last Updated: {safety_data.get('last_updated', 'Unknown')}\n"
        )

        if warnings:
            response += "\nWarnings:\n" + "\n".join(warnings)
        
        return {"message": response, "status": "success"}
    except Exception as e:
        logging.error(f"Error in get_safety_score_debug for {ticker}: {str(e)}", exc_info=True)
        return {"message": f"Error in get_safety_score_debug: {str(e)}", "status": "error"}



def fetch_sp500_data(limit=None):
    companies = get_companies_from_database(limit)
    logging.info(f"Fetching data for {len(companies)} companies")
    data = []
    for ticker in companies:
        try:
            stock = yf.Ticker(ticker)
            info = stock.info
            if info is None:
                logging.warning(f"No info available for {ticker}")
                continue
            
            # Fetch historical volatility
            volatility = get_historical_volatility(ticker)
            
            # Fetch institutional ownership using finvizfinance
            finviz_stock = finvizfinance(ticker)
            stock_fundament = finviz_stock.ticker_fundament()
            institutional_ownership = stock_fundament.get('Inst Own', None)

            # Log raw data
            logging.info(f"{ticker} raw data - Market Cap: {info.get('marketCap')}, "
                         f"Volume: {info.get('averageVolume')}, Beta: {info.get('beta')}, "
                         f"Institutional Ownership: {institutional_ownership}")
            
            data.append({
                'ticker': ticker,
                'market_cap': info.get('marketCap'),
                'volatility': volatility,  # Now using historical volatility
                'volume': info.get('averageVolume'),
                'beta': info.get('beta'),
                'institutional_ownership': institutional_ownership
            })
            logging.info(f"Successfully fetched data for {ticker}")
        except Exception as e:
            logging.warning(f"Error fetching data for {ticker}: {e}")
    logging.info(f"Successfully fetched data for {len(data)} out of {len(companies)} companies")
    return data


def clear_company_safety_scores():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("DELETE FROM company_safety_scores")
    conn.commit()
    conn.close()
    logging.info("Cleared all entries from company_safety_scores table")

def calculate_percentiles(data):
    logging.info(f"Calculating percentiles for data: {data[:10]}...")  # Log first 10 values
    numeric_data = [float(value) for value in data if value is not None]
    if not numeric_data:
        return None

    result = {str(i): np.percentile(numeric_data, i) for i in range(0, 101, 5)}  # Calculate every 5th percentile
    logging.info(f"Calculated percentiles: {result}")
    return result


def update_sp500_safety_metrics(limit=None):
    ensure_sp500_safety_metrics_schema()
    try:
        sp500_data = fetch_sp500_data(limit)
        
        if not sp500_data:
            logging.error("Failed to fetch company data")
            return

        metrics = {
            'market_cap': [],
            'volatility': [],
            'volume': [],
            'beta': [],
            'institutional_ownership': []
        }

        for d in sp500_data:
            for metric in metrics:
                value = d[metric]
                if value is not None:
                    if isinstance(value, str):
                        if value == '-':
                            continue  # Skip this value if it's a dash
                        try:
                            value = float(value.strip('%'))
                        except ValueError:
                            logging.warning(f"Could not convert {value} to float for {metric}")
                            continue
                    metrics[metric].append(value)
            
            # Log raw data for each company
            logging.info(f"{d['ticker']} raw data: {d}")

        averages = {}
        for metric, values in metrics.items():
            if values:
                try:
                    averages[metric] = sum(values) / len(values)
                    logging.info(f"{metric} average: {averages[metric]}")
                except TypeError as e:
                    logging.error(f"Error calculating average for {metric}: {e}")
                    logging.error(f"Values: {values}")
                    averages[metric] = None
            else:
                averages[metric] = None

        percentiles = {}
        for metric, values in metrics.items():
            if values:
                percentiles[metric] = calculate_percentiles(values)
                logging.info(f"{metric} percentiles: {percentiles[metric]}")
                logging.info(f"{metric} sample values: {values[:10]}")  # Log first 10 values
            else:
                percentiles[metric] = None

        conn = sqlite3.connect(DB_NAME)
        c = conn.cursor()

        # Update sp500_safety_metrics table
        c.execute('''INSERT OR REPLACE INTO sp500_safety_metrics
                     (update_date, market_cap_percentiles, volatility_percentiles, 
                      volume_percentiles, beta_percentiles, institutional_ownership_percentiles,
                      average_values)
                     VALUES (?, ?, ?, ?, ?, ?, ?)''',
                  (datetime.now().date().isoformat(),
                   json.dumps(percentiles['market_cap']),
                   json.dumps(percentiles['volatility']),
                   json.dumps(percentiles['volume']),
                   json.dumps(percentiles['beta']),
                   json.dumps(percentiles['institutional_ownership']),
                   json.dumps(averages)))

        # Update individual company scores
        for company in sp500_data:
            ticker = company['ticker']
            scores = calculate_company_safety_score(company, percentiles)
            
            # Ensure all required scores are present
            required_scores = ['overall_score', 'market_cap', 'volatility', 'volume', 'beta', 'institutional_ownership']
            for score in required_scores:
                if score not in scores:
                    scores[score] = 50  # Assign a middle score if missing
            
            transformed_score = calculate_transformed_safety_score(scores['overall_score'])
            
            c.execute('''INSERT OR REPLACE INTO company_safety_scores
                        (ticker, overall_score, market_cap_score, volatility_score,
                        volume_score, beta_score, institutional_ownership_score, last_updated, transformed_score)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    (ticker, scores['overall_score'], scores['market_cap'], scores['volatility'],
                    scores['volume'], scores['beta'], scores['institutional_ownership'],
                    datetime.now().isoformat(), transformed_score))
            
            # Log individual company scores
            logging.info(f"{ticker} scores: {scores}")

        conn.commit()
        conn.close()
        update_all_transformed_scores()
        logging.info("Successfully updated S&P 500 safety metrics and individual company scores")
    except Exception as e:
        logging.error(f"Error in update_sp500_safety_metrics: {e}", exc_info=True)

def get_latest_sp500_metrics():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''SELECT * FROM sp500_safety_metrics 
                 ORDER BY update_date DESC LIMIT 1''')
    row = c.fetchone()
    conn.close()
    
    if row:
        return {
            'market_cap': json.loads(row[1]),
            'volatility': json.loads(row[2]),
            'volume': json.loads(row[3]),
            'beta': json.loads(row[4]),
            'institutional_ownership': json.loads(row[5]),
            'averages': json.loads(row[6])
        }
    return None


def percentile_score(value, percentiles):
    if value is None or percentiles is None:
        return 50  # Return middle score if value is None or percentiles are not available

    percentile_values = sorted(percentiles.items(), key=lambda x: float(x[0]))
    for percentile, threshold in percentile_values:
        if value <= threshold:
            return int(percentile)
    return 100


def calculate_company_safety_score(company_data, percentiles):
    scores = {}
    for metric in ['market_cap', 'volatility', 'volume', 'beta', 'institutional_ownership']:
        value = company_data.get(metric)
        if value is not None and metric in percentiles and percentiles[metric] is not None:
            try:
                scores[metric] = percentile_score(value, percentiles[metric])
                
                # Apply additional penalty for small market cap
                if metric == 'market_cap':
                    if scores[metric] < 50:  # If market cap is below median
                        penalty = (50 - scores[metric]) / 2  # Calculate penalty
                        scores[metric] = max(0, scores[metric] - penalty)  # Apply penalty, but don't go below 0
                
            except Exception as e:
                logging.error(f"Error calculating score for {metric}: {e}")
                logging.error(f"Value: {value}, Percentiles: {percentiles[metric]}")
                scores[metric] = 50  # Assign a middle score if there's an error
        else:
            logging.warning(f"Missing data for {metric}. Assigning default score.")
            scores[metric] = 50  # Assign a middle score if data is missing

    if scores:
        overall_score = sum(scores.values()) / len(scores)
        scores['overall_score'] = round(overall_score)
    else:
        scores['overall_score'] = None

    return scores



def calculate_safety_score(ticker):
    ticker = ticker.upper()  # Convert ticker to uppercase
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    # Try to fetch the stored score first
    c.execute("SELECT * FROM company_safety_scores WHERE ticker = ?", (ticker,))
    row = c.fetchone()
    if row:
        transformed_score = calculate_transformed_safety_score(row[1])
        conn.close()
        return {
            'score': row[1],  # Original overall score
            'transformed_score': transformed_score,  # New transformed score
            'components': {  # This should remain a dictionary with specific keys
                'market_cap': row[2],
                'volatility': row[3],
                'volume': row[4],
                'beta': row[5],
                'institutional_ownership': row[6]
            },
            'last_updated': row[7],
            'used_averages': json.loads(row[8]) if row[8] else {},
            'market_cap': row[10]  # Fetch market_cap from the database
        }

    # If no stored score, calculate it
    stock_info = fetch_stock_info(ticker)
    sp500_metrics = get_latest_sp500_metrics()
    
    if not sp500_metrics or not stock_info:
        conn.close()
        return None

    market_cap = stock_info.get('marketCap')
    historical_volatility = get_historical_volatility(ticker)
    averages = sp500_metrics['averages']

    def safe_percentile_score(value, percentiles, average, reverse=False):
        if value is None:
            return 50  # Middle score if no data
        score = percentile_score(value, percentiles)
        return 100 - score if reverse else score

    scores = {}
    used_averages = {}

    # Market Cap
    scores['market_cap'] = safe_percentile_score(market_cap, sp500_metrics['market_cap'], averages['market_cap'])
    used_averages['market_cap'] = market_cap is None

    # Apply additional penalty for small market cap
    if scores['market_cap'] < 50:
        penalty = (50 - scores['market_cap']) / 2
        scores['market_cap'] = max(0, scores['market_cap'] - penalty)

    # Volatility
    scores['volatility'] = safe_percentile_score(historical_volatility, sp500_metrics['volatility'], averages['volatility'], reverse=True)
    used_averages['volatility'] = historical_volatility is None

    # Volume
    volume = stock_info.get('averageVolume')
    scores['volume'] = safe_percentile_score(volume, sp500_metrics['volume'], averages['volume'])
    used_averages['volume'] = volume is None

    # Beta
    beta = stock_info.get('beta')
    if beta is not None:
        beta_score = safe_percentile_score(abs(beta - 1), sp500_metrics['beta'], averages['beta'], reverse=True)
    else:
        beta_score = 50  # Middle score if no data
    scores['beta'] = beta_score
    used_averages['beta'] = beta is None

    # Institutional Ownership
    inst_own = stock_info.get('institutionalOwnership')
    scores['institutional_ownership'] = safe_percentile_score(inst_own, sp500_metrics['institutional_ownership'], averages['institutional_ownership'])
    used_averages['institutional_ownership'] = inst_own is None

    # Calculate overall score
    overall_score = sum(scores.values()) / len(scores)
    
    # Calculate transformed score
    transformed_score = calculate_transformed_safety_score(overall_score)

    # Store the calculated scores
    c.execute('''INSERT OR REPLACE INTO company_safety_scores
                 (ticker, overall_score, market_cap_score, volatility_score,
                  volume_score, beta_score, institutional_ownership_score,
                  last_updated, used_averages, transformed_score, market_cap)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
              (ticker, overall_score, scores['market_cap'], scores['volatility'],
               scores['volume'], scores['beta'], scores['institutional_ownership'],
               datetime.now().isoformat(), json.dumps(used_averages), transformed_score, market_cap))
    conn.commit()
    conn.close()

    return {
        'score': overall_score,
        'transformed_score': transformed_score,
        'components': scores,
        'last_updated': datetime.now().isoformat(),
        'used_averages': used_averages,
        'market_cap': market_cap
    }


    def safe_percentile_score(value, percentiles, average, reverse=False):
        if value is None:
            return 50  # Middle score if no data
        score = percentile_score(value, percentiles)
        return 100 - score if reverse else score

    scores = {}
    used_averages = {}

    # Market Cap
    market_cap = stock_info.get('marketCap')
    scores['market_cap'] = safe_percentile_score(market_cap, sp500_metrics['market_cap'], averages['market_cap'])
    used_averages['market_cap'] = market_cap is None

    # Apply additional penalty for small market cap
    if scores['market_cap'] < 50:
        penalty = (50 - scores['market_cap']) / 2
        scores['market_cap'] = max(0, scores['market_cap'] - penalty)

    # Volatility
    scores['volatility'] = safe_percentile_score(historical_volatility, sp500_metrics['volatility'], averages['volatility'], reverse=True)
    used_averages['volatility'] = historical_volatility is None

    # Volume
    volume = stock_info.get('averageVolume')
    scores['volume'] = safe_percentile_score(volume, sp500_metrics['volume'], averages['volume'])
    used_averages['volume'] = volume is None

    # Beta
    beta = stock_info.get('beta')
    if beta is not None:
        beta_score = safe_percentile_score(abs(beta - 1), sp500_metrics['beta'], averages['beta'], reverse=True)
    else:
        beta_score = 50  # Middle score if no data
    scores['beta'] = beta_score
    used_averages['beta'] = beta is None

    # Institutional Ownership
    inst_own = stock_info.get('institutionalOwnership')
    scores['institutional_ownership'] = safe_percentile_score(inst_own, sp500_metrics['institutional_ownership'], averages['institutional_ownership'])
    used_averages['institutional_ownership'] = inst_own is None

    # Calculate overall score
    overall_score = sum(scores.values()) / len(scores)
    
    # Calculate transformed score
    transformed_score = calculate_transformed_safety_score(overall_score)

    # Store the calculated scores
    c.execute('''INSERT OR REPLACE INTO company_safety_scores
                 (ticker, overall_score, market_cap_score, volatility_score,
                  volume_score, beta_score, institutional_ownership_score,
                  last_updated, used_averages, transformed_score)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
              (ticker, overall_score, scores['market_cap'], scores['volatility'],
               scores['volume'], scores['beta'], scores['institutional_ownership'],
               datetime.now().isoformat(), json.dumps(used_averages), transformed_score))
    conn.commit()
    conn.close()

    return {
        'score': overall_score,
        'transformed_score': transformed_score,
        'components': scores,
        'last_updated': datetime.now().isoformat(),
        'used_averages': used_averages,
        'market_cap': market_cap
    }

def get_companies_from_database(limit=None):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    if limit:
        c.execute("SELECT DISTINCT ticker FROM earnings LIMIT ?", (limit,))
    else:
        c.execute("SELECT DISTINCT ticker FROM earnings")
    companies = [row[0] for row in c.fetchall()]
    conn.close()
    return companies

def fetch_institutional_ownership(ticker):
    stock = finvizfinance(ticker)
    stock_fundament = stock.ticker_fundament()
    institutional_ownership = stock_fundament.get('Inst Own', None)
    return institutional_ownership

def ensure_sp500_safety_metrics_schema():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    
    # Check if average_values column exists
    c.execute("PRAGMA table_info(sp500_safety_metrics)")
    columns = [column[1] for column in c.fetchall()]
    
    if 'average_values' not in columns:
        # Add the average_values column
        c.execute("ALTER TABLE sp500_safety_metrics ADD COLUMN average_values TEXT")
        logging.info("Added average_values column to sp500_safety_metrics table")
    
    conn.commit()
    conn.close()

def update_company_safety_scores_table():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    try:
        c.execute("PRAGMA table_info(company_safety_scores)")
        columns = [column[1] for column in c.fetchall()]
        if 'used_averages' not in columns:
            c.execute('''ALTER TABLE company_safety_scores ADD COLUMN used_averages TEXT''')
            conn.commit()
            logging.info("Added 'used_averages' column to company_safety_scores table")
        else:
            logging.info("'used_averages' column already exists in company_safety_scores table")
    except sqlite3.Error as e:
        logging.error(f"Error updating company_safety_scores table: {e}")
    finally:
        conn.close()

def calculate_transformed_safety_score(safety_score):
    normalized_score = (safety_score - 50) / 8.33
    transformed_score = 1 / (1 + math.exp(-normalized_score))
    return (transformed_score - 0.002) / 0.996

def update_safety_scores_in_db():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT ticker, overall_score FROM company_safety_scores")
    for row in c.fetchall():
        ticker, overall_score = row
        transformed_score = calculate_transformed_safety_score(overall_score)
        c.execute("UPDATE company_safety_scores SET transformed_score = ? WHERE ticker = ?", 
                  (transformed_score, ticker))
    conn.commit()
    conn.close()

def update_all_transformed_scores():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("SELECT ticker, overall_score FROM company_safety_scores")
    for ticker, overall_score in c.fetchall():
        transformed_score = calculate_transformed_safety_score(overall_score)
        c.execute("UPDATE company_safety_scores SET transformed_score = ? WHERE ticker = ?", 
                  (transformed_score, ticker))
    conn.commit()
    conn.close()
    logging.info("Updated all transformed scores")

def check_market_cap_column():
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute("PRAGMA table_info(company_safety_scores)")
    columns = [column[1] for column in c.fetchall()]
    conn.close()
    return 'market_cap' in columns