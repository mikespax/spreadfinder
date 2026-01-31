import requests
import anthropic
from anthropic import Anthropic, HUMAN_PROMPT, AI_PROMPT
from openai import OpenAI
import json
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer
from services.market_data import fetch_stock_price, fetch_options_chain, fetch_next_earnings, fetch_news_data
from services.indicators import fetch_and_calculate_indicators
from collections import Counter
import re
import os
from functools import wraps
from datetime import datetime, timedelta
import pandas as pd
from config import Config
from utils.cache import local_cache
import praw
from bs4 import BeautifulSoup
import time
from requests.exceptions import RequestException
import sys
from config import Config
import random
import string
import subprocess
from services.proxy_service import make_request_with_proxy, test_proxy_connection, fetch_ip
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from cachetools import TTLCache
from functools import lru_cache
import logging
from typing import List, Dict
from utils.shared_functions import format_analysis_text, parse_ai_response, deepseek_analysis

# AI Model Configuration Flags
USE_ANTHROPIC = False
USE_DEEPSEEK = False
USE_GPT4O_MINI = True

if USE_ANTHROPIC:
    from anthropic import Anthropic, HUMAN_PROMPT, AI_PROMPT
    anthropic_client = Anthropic(api_key=Config.ANTHROPIC_API_KEY)

if USE_DEEPSEEK:
    from openai import OpenAI
    deepseek_client = OpenAI(api_key=Config.DEEPSEEK_API_KEY, base_url="https://api.deepseek.com")

if USE_GPT4O_MINI:
    gpt4o_mini_client = OpenAI(api_key=Config.GPT4O_MINI_API_KEY, base_url=Config.GPT4O_MINI_BASE_URL)

logging.getLogger().setLevel(logging.INFO)

# 6 hours in seconds
CACHE_EXPIRATION = 6 * 60 * 60

# Create a cache with a maximum of 1000 items and 6-hour expiration
cache = TTLCache(maxsize=1000, ttl=CACHE_EXPIRATION)
# 24 hours in seconds
API_CACHE_EXPIRATION = 24 * 60 * 60

api_cache = TTLCache(maxsize=1000, ttl=API_CACHE_EXPIRATION)

# Google Custom Search
google_api_key = Config.GOOGLE_API_KEY
search_engine_id = Config.SEARCH_ENGINE_ID

news_api_key = Config.NEWS_API_KEY

# Reddit
reddit_client_id = Config.REDDIT_CLIENT_ID
reddit_client_secret = Config.REDDIT_CLIENT_SECRET
reddit_user_agent = Config.REDDIT_USER_AGENT

def cached(cache_obj):
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            cache_key = f"{func.__name__}:{args}:{kwargs}"
            if cache_key in cache_obj:
                return cache_obj[cache_key]
            result = func(*args, **kwargs)
            cache_obj[cache_key] = result
            return result
        return wrapper
    return decorator


def suppress_debug(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        logger = logging.getLogger()
        original_level = logger.level
        logger.setLevel(logging.ERROR)
        try:
            return func(*args, **kwargs)
        finally:
            logger.setLevel(original_level)
    return wrapper

def vader_sentiment_analysis(text):
    analyzer = SentimentIntensityAnalyzer()
    return analyzer.polarity_scores(text)

@cached(cache)
def fetch_reddit_sentiment(ticker, num_posts=10):
    try:
        reddit = praw.Reddit(client_id=Config.REDDIT_CLIENT_ID,
                             client_secret=Config.REDDIT_CLIENT_SECRET,
                             user_agent=Config.REDDIT_USER_AGENT)
        subreddits = ['wallstreetbets', 'stocks', 'investing']
        posts = []
        for subreddit in subreddits:
            for post in reddit.subreddit(subreddit).search(f"{ticker}", limit=num_posts, sort="hot"):
                posts.append({"title": post.title, "score": post.score})
        analyzer = SentimentIntensityAnalyzer()
        sentiment_score = 0
        sample_posts = []
        for post in posts:
            text = post['title'].lower()
            scores = analyzer.polarity_scores(text)
            sentiment_score += scores['compound']
            sample_posts.append({"title": post['title'], "score": scores['compound']})
        average_sentiment = sentiment_score / len(posts) if posts else 0
        sentiment = "Positive" if average_sentiment > 0 else "Negative" if average_sentiment < 0 else "Neutral"
        return {
            "sentiment": sentiment,
            "score": average_sentiment,
            "sample_posts": sample_posts[:num_posts]
        }
    except Exception as e:
        logging.error(f"Error fetching Reddit sentiment for {ticker}: {str(e)}")
        return {
            "sentiment": "Unknown",
            "score": 0,
            "sample_posts": [],
            "error": str(e)
        }

@cached(cache)
@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=4, max=10))
def google_search(ticker, num_results=3):
    query = f"{ticker} stock analysis news"
    url = f'https://www.googleapis.com/customsearch/v1?q={query}&key={Config.GOOGLE_API_KEY}&cx={Config.SEARCH_ENGINE_ID}&num={num_results}'
    try:
        response = requests.get(url)
        response.raise_for_status()  # Raises an HTTPError for bad responses
        return response.json()
    except Exception as e:
        logging.error(f"Error performing Google search for {ticker}: {str(e)}")
        raise

@cached(cache)
@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=4, max=6))
def analyze_sentiment(ticker: str, news_data: Dict = None) -> float:
    logging.info(f"Analyzing sentiment for {ticker}")
    
    try:
        if not news_data:
            news_data = fetch_news_data(ticker)
        
        if not news_data:
            logging.warning(f"No news data found for sentiment analysis for {ticker}")
            return 0
        
        texts = news_data.get('content', []) + news_data.get('headline', [])
        
        logging.debug(f"Number of texts to analyze for {ticker}: {len(texts)}")
        
        if not texts:
            logging.warning(f"No texts found for sentiment analysis for {ticker}")
            return 0
        
        sentiments = []
        for text in texts:
            try:
                sentiment = vader_sentiment_analysis(text)
                sentiments.append(sentiment)
                #logging.debug(f"VADER sentiment for text: {sentiment}")
            except Exception as e:
                logging.error(f"Error in VADER analysis: {str(e)}", exc_info=True)
        
        if sentiments:
            combined_sentiment = sum([s['compound'] for s in sentiments]) / len(sentiments)
            logging.info(f"Combined sentiment for {ticker}: {combined_sentiment}")
        else:
            combined_sentiment = 0
            logging.warning(f"No sentiments calculated for {ticker}, returning 0")
        
        return combined_sentiment
    
    except Exception as e:
        logging.error(f"Error in analyze_sentiment for {ticker}: {str(e)}", exc_info=True)
        return 0


def calculate_put_call_ratio(options_chain):
    call_volume = sum(vol for vol, side in zip(options_chain['Volume'], options_chain['Option Side']) if side.lower() == 'call')
    put_volume = sum(vol for vol, side in zip(options_chain['Volume'], options_chain['Option Side']) if side.lower() == 'put')
    return put_volume / call_volume if call_volume > 0 else float('inf')

def calculate_max_pain(options_chain):
    underlying_price = float(options_chain['Underlying Price'][0])
    strikes = sorted(set(options_chain['Strike']))

    def total_pain(strike):
        call_pain = sum(
            max(0, strike - float(call_strike)) * float(oi)
            for call_strike, oi, side in zip(options_chain['Strike'], options_chain['Open Interest'], options_chain['Option Side'])
            if side.lower() == 'call'
        )
        put_pain = sum(
            max(0, float(put_strike) - strike) * float(oi)
            for put_strike, oi, side in zip(options_chain['Strike'], options_chain['Open Interest'], options_chain['Option Side'])
            if side.lower() == 'put'
        )
        return call_pain + put_pain

    max_pain_strike = min(strikes, key=total_pain)
    #logging.info(f"Calculated max pain: {max_pain_strike}")
    return max_pain_strike

@cached(cache)
@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=4, max=10),
    retry=retry_if_exception_type(RequestException)
)
def fetch_candles_for_ai(ticker, expiration_date, resolution='4H', use_cached=True):
    end_date = datetime.now()
    days_until_expiration = (expiration_date - end_date).days
    start_date = end_date - timedelta(days=90)
    start_timestamp = int(start_date.timestamp())
    end_timestamp = int(end_date.timestamp())
    logging.info(f"Fetching candles for {ticker} from {start_date} to {end_date}")

    cache_key = f"candles_ai_{ticker}_{resolution}_{start_timestamp}_{end_timestamp}"
    cached_data = local_cache.get(cache_key)
    if cached_data and use_cached:
        logging.info(f"Returning cached data for {ticker}")
        return cached_data

    url = f"{Config.CANDLES_URL}{resolution}/{ticker}/"
    headers = {
        'Authorization': f'Bearer {Config.API_KEY}',
        'accept': '*/*',
    }
    params = {
        'from': start_timestamp,
        'to': end_timestamp,
        'token': Config.API_KEY,
        'format': 'json'
    }

    try:
        response = requests.get(url, headers=headers, params=params)
        response.raise_for_status()
        data = response.json()
        if data['s'] != 'ok':
            logging.error(f"Error fetching data for {ticker}: {data}")
            return None

        df = pd.DataFrame({
            'timestamp': pd.to_datetime(data['t'], unit='s'),
            'open': data['o'],
            'high': data['h'],
            'low': data['l'],
            'close': data['c'],
            'volume': data['v']
        })
        df.set_index('timestamp', inplace=True)
        logging.info(f"Received {len(df)} candles for {ticker}")
        logging.info(f"Data range: from {df.index.min()} to {df.index.max()}")

        # Format candles for AI
        candles = df.reset_index().to_dict('records')
        formatted_candles = [
            {
                'date': candle['timestamp'].strftime('%Y-%m-%d %H:%M:%S'),
                'open': round(candle['open'], 2),
                'high': round(candle['high'], 2),
                'low': round(candle['low'], 2),
                'close': round(candle['close'], 2),
                'volume': int(candle['volume'])
            }
            for candle in candles
        ]

        # Calculate some additional metrics
        latest_close = formatted_candles[-1]['close']
        highest_high = max(candle['high'] for candle in formatted_candles)
        lowest_low = min(candle['low'] for candle in formatted_candles)
        total_volume = sum(candle['volume'] for candle in formatted_candles)
        avg_volume = total_volume / len(formatted_candles)

        summary = {
            'period': f'Last {max(30, days_until_expiration * 2)} days',
            'resolution': resolution,
            'latest_close': latest_close,
            'highest_high': highest_high,
            'lowest_low': lowest_low,
            'avg_volume': int(avg_volume),
            'total_candles': len(formatted_candles)
        }

        result = {
            'summary': summary,
            'candles': formatted_candles
        }

        local_cache.set(cache_key, result)
        return result

    except requests.exceptions.RequestException as e:
        logging.error(f"Error fetching candle data for {ticker}: {e}")
        raise  # Re-raise the exception to trigger the retry
    except Exception as e:
        logging.error(f"Unexpected error fetching candle data for {ticker}: {e}")
        return None

        
def generate_oi_distribution(options_chain):
    calls_oi = {}
    puts_oi = {}
    for strike, oi, side in zip(options_chain['Strike'], options_chain['Open Interest'], options_chain['Option Side']):
        if side.lower() == 'call':
            calls_oi[strike] = calls_oi.get(strike, 0) + oi
        else:
            puts_oi[strike] = puts_oi.get(strike, 0) + oi
    
    total_oi = sum(calls_oi.values()) + sum(puts_oi.values())
    
    return {
        'calls_oi_percentage': {strike: (oi / total_oi) * 100 for strike, oi in calls_oi.items()},
        'puts_oi_percentage': {strike: (oi / total_oi) * 100 for strike, oi in puts_oi.items()},
    }

def get_notable_strikes(options_chain, num_strikes=5):
    strikes = options_chain['Strike']
    oi = options_chain['Open Interest']
    volume = options_chain['Volume']
    
    # Strikes with highest OI
    highest_oi_strikes = sorted(zip(strikes, oi), key=lambda x: x[1], reverse=True)[:num_strikes]
    
    # Strikes with highest volume
    highest_volume_strikes = sorted(zip(strikes, volume), key=lambda x: x[1], reverse=True)[:num_strikes]
    
    return {
        'highest_oi_strikes': [{'strike': strike, 'oi': oi} for strike, oi in highest_oi_strikes],
        'highest_volume_strikes': [{'strike': strike, 'volume': vol} for strike, vol in highest_volume_strikes]
    }

def get_iv_summary(options_chain):
    iv_values = [iv for iv in options_chain['IV'] if iv is not None]
    return {
        'avg_iv': round(sum(iv_values) / len(iv_values), 2),
        'atm_iv': round(options_chain['IV'][len(options_chain['IV']) // 2], 2)  # Assuming ATM is in the middle
    }

def cache_anthropic_response(item_id, analysis):
    cache_key = f"anthropic_response_{item_id}"
    local_cache.set(cache_key, analysis)

def get_cached_anthropic_response(item_id):
    cache_key = f"anthropic_response_{item_id}"
    return local_cache.get(cache_key)

@cached(cache)
def fetch_finviz_data(ticker):
    url = f"https://finviz.com/quote.ashx?t={ticker}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    }
    try:
        response = make_request_with_proxy(url, headers)
        soup = BeautifulSoup(response.text, 'html.parser')
        table = soup.find('table', class_='snapshot-table2')
        if not table:
            raise ValueError("Could not find the expected table on Finviz page")
        data = {}
        for row in table.find_all('tr'):
            cols = row.find_all('td')
            for i in range(0, len(cols), 2):
                data[cols[i].text] = cols[i + 1].text
        return data
    except Exception as e:
        logging.error(f"Error fetching Finviz data for {ticker}: {str(e)}")
        return {}

def clean_finviz_data(finviz_data):
    cleaned_data = {}
    for key, value in finviz_data.items():
        if value and value.strip() and value != '-' and value != 'N/A':
            cleaned_data[key] = value.strip()
    return cleaned_data

def format_finviz_data(finviz_data):
    cleaned_data = clean_finviz_data(finviz_data)
    formatted_data = json.dumps(cleaned_data, indent=2)
    return formatted_data

@cached(cache)
def fetch_stocktwits_trending_tickers(limit=30):
    url = "https://api.stocktwits.com/api/2/trending/symbols.json"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    }
    try:
        response = make_request_with_proxy(url, headers)
        data = response.json()
        trending_symbols = [symbol['symbol'] for symbol in data.get('symbols', [])]
        return trending_symbols[:limit]
    except Exception as e:
        logging.error(f"Error fetching StockTwits trending tickers: {str(e)}")
        return []

@cached(cache)
def fetch_stocktwits_sentiment(ticker, num_messages=10):
    url = f"https://api.stocktwits.com/api/2/streams/symbol/{ticker}.json"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    }
    try:
        response = make_request_with_proxy(url, headers)
        data = response.json()
        analyzer = SentimentIntensityAnalyzer()
        messages = [message['body'] for message in data.get('messages', [])][:num_messages]
        sentiment_score = 0
        for message in messages:
            scores = analyzer.polarity_scores(message)
            sentiment_score += scores['compound']
        average_sentiment = sentiment_score / len(messages) if messages else 0
        sentiment = "Positive" if average_sentiment > 0 else "Negative" if average_sentiment < 0 else "Neutral"
        return {
            "sentiment": sentiment,
            "score": average_sentiment,
            "sample_messages": messages
        }
    except Exception as e:
        logging.error(f"Error fetching StockTwits sentiment for {ticker}: {str(e)}")
        return {}

def process_news_data(ticker, news_data):
    if not news_data:
        return None

    headlines = news_data.get('headline', [])[:20]
    content = news_data.get('content', [])
    
    overall_sentiment = analyze_sentiment(ticker, news_data)
    
    key_topics = extract_key_topics(content)
    
    publication_frequency = len(headlines)
    
    sources = Counter(news_data.get('source', [])).most_common(3)
    
    return {
        'headlines': headlines,
        'sentiment': overall_sentiment,
        'key_topics': key_topics,
        'publication_frequency': publication_frequency,
        'top_sources': sources
    }

def extract_key_topics(texts, n=3):
    words = [word for text in texts for word in text.split()]
    return [word for word, _ in Counter(words).most_common(n)]