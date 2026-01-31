import numpy as np
import pandas as pd
import requests
import logging
import os
from datetime import datetime, timedelta
from config import Config
from utils.cache import LocalCache, local_cache
from functools import lru_cache

local_cache = LocalCache()

logging.basicConfig(level=logging.DEBUG)

def calculate_supertrend(data, atr_period=10, factor=3):
    high = data['high']
    low = data['low']
    close = data['close']

    # Calculate ATR
    tr1 = pd.DataFrame(high - low)
    tr2 = pd.DataFrame(abs(high - close.shift(1)))
    tr3 = pd.DataFrame(abs(low - close.shift(1)))
    frames = [tr1, tr2, tr3]
    tr = pd.concat(frames, axis=1, join='inner').max(axis=1)
    atr = tr.ewm(alpha=1/atr_period, adjust=False).mean()

    # Calculate SuperTrend
    upperband = pd.Series((high + low) / 2 + factor * atr)
    lowerband = pd.Series((high + low) / 2 - factor * atr)
    supertrend = pd.Series(0.0, index=close.index)

    for i in range(1, len(supertrend)):
        if close.iloc[i] > upperband.iloc[i-1]:
            supertrend.iloc[i] = lowerband.iloc[i]
        elif close.iloc[i] < lowerband.iloc[i-1]:
            supertrend.iloc[i] = upperband.iloc[i]
        else:
            supertrend.iloc[i] = supertrend.iloc[i-1]
            if supertrend.iloc[i] < lowerband.iloc[i]:
                supertrend.iloc[i] = lowerband.iloc[i]
            elif supertrend.iloc[i] > upperband.iloc[i]:
                supertrend.iloc[i] = upperband.iloc[i]

    # Determine trend direction
    trend = pd.Series(1, index=close.index)
    trend[close < supertrend] = -1

    return supertrend, trend


def calculate_rsi(data, period=14):
    delta = data['close'].diff()
    gain = (delta.where(delta > 0, 0)).rolling(window=period).mean()
    loss = (-delta.where(delta < 0, 0)).rolling(window=period).mean()
    rs = gain / loss
    return 100 - (100 / (1 + rs))

def calculate_latest_intraday_change(data):
    return (data['close'].pct_change() * 100).iloc[-1]

def calculate_intraday_change(data):
    try:
        if len(data) < 2:
            logging.warning(f"Not enough data points to calculate change. Data points: {len(data)}")
            return None
        
        current_price = data['close'].iloc[-1]
        current_date = data.index[-1]
        
        # Find the last close price from a different day
        for i in range(len(data) - 2, -1, -1):
            if data.index[i].date() < current_date.date():
                previous_close = data['close'].iloc[i]
                previous_date = data.index[i]
                break
        else:
            # If we can't find a previous day's close, use the earliest available price
            previous_close = data['close'].iloc[0]
            previous_date = data.index[0]
        
        logging.debug(f"Change calculation:")
        logging.debug(f"Previous close ({previous_date}): {previous_close}")
        logging.debug(f"Current price ({current_date}): {current_price}")
        
        change = ((current_price - previous_close) / previous_close) * 100
        
        logging.debug(f"Calculated change: {change:.2f}%")
        
        return change
    except Exception as e:
        logging.error(f"Error calculating change: {str(e)}")
        return None

def calculate_sma(candle_data, period):
    closes = [candle['close'] for candle in candle_data['candles']]
    return np.convolve(closes, np.ones(period), 'valid') / period

@lru_cache(maxsize=None)
def fetch_and_calculate_indicators(ticker, resolution='4H', force_fresh=False, lookback_days=30):
    end_date = datetime.now()
    start_date = end_date - timedelta(days=lookback_days)
    start_timestamp = int(start_date.timestamp())
    end_timestamp = int(end_date.timestamp())
    
    cache_key = f"indicators_{ticker}_{resolution}_{start_timestamp}_{end_timestamp}"
    
    if not force_fresh:
        cached_data = local_cache.get(cache_key)
        if cached_data:
            logging.debug(f"Returning cached data for {ticker}")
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
        logging.info(f"Fetching {'fresh' if force_fresh else 'cached'} data for {ticker}")
        response = requests.get(url, headers=headers, params=params)
        response.raise_for_status()
        data = response.json()

        if data['s'] != 'ok':
            logging.error(f"Error fetching data for {ticker}: {data}")
            return None, None, None

        df = pd.DataFrame({
            'timestamp': pd.to_datetime(data['t'], unit='s'),
            'open': data['o'],
            'high': data['h'],
            'low': data['l'],
            'close': data['c'],
            'volume': data['v']
        })
        df.set_index('timestamp', inplace=True)
        df.sort_index(inplace=True)

        logging.debug(f"Fetched data for {ticker}:")
        logging.debug(f"Data range: {df.index[0]} to {df.index[-1]}")
        logging.debug(f"Number of data points: {len(df)}")
        #logging.debug(f"Last 5 data points:\n{df.tail()}")

        # Calculate Supertrend
        df['supertrend'], df['trend'] = calculate_supertrend(df)

        # Calculate RSI
        df['rsi'] = calculate_rsi(df)

        # Calculate intraday change
        intraday_change = calculate_intraday_change(df)

        latest_trend = 'bullish' if df['trend'].iloc[-1] > 0 else 'bearish'
        latest_rsi = round(df['rsi'].iloc[-1])  # Rounded to whole number
        latest_intraday_change = round(intraday_change, 2) if intraday_change is not None else None

        result = (latest_trend.lower(), latest_rsi, latest_intraday_change)

        logging.info(f"{ticker} - Trend: {latest_trend}, RSI: {latest_rsi}, Intraday Change: {latest_intraday_change}%")

        if not force_fresh:
            local_cache.set(cache_key, result)

        return result

    except requests.exceptions.RequestException as e:
        logging.error(f"Error fetching data for {ticker}: {e}")
        return None, None, None