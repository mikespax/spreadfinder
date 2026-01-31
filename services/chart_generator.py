import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from io import BytesIO
import base64
from datetime import datetime, timedelta
from urllib.parse import urlencode
import numpy as np
import pandas as pd
from scipy.stats import norm
import logging
import tempfile
import matplotlib.ticker as ticker
import traceback

from services.ai import fetch_candles_for_ai
from services.logging_utils import suppress_logging
from utils.shared_functions import clean_price


# Configure logging
logging.basicConfig(level=logging.DEBUG)

GENERATE_CHARTS = True

# Add these at the top of your file, after the imports
max_pain_color = 'magenta'
max_pain_style = '-.'
high_oi_colors = ['cyan', 'yellow', 'orange', 'pink']

def force_debug(message):
    print(f"DEBUG: {message}")
    logging.debug(message)
    
def generate_trade_chart(item, options_chain, max_pain):
    logging.debug(f"generate_trade_chart received item: {item}")
    logging.debug(f"generate_trade_chart received options_chain keys: {options_chain.keys()}")
    logging.debug(f"generate_trade_chart received max_pain: {max_pain}")

    if 'ticker' not in item or 'expiration_date' not in item:
        force_debug("Error: 'ticker' or 'expiration_date' not found in item dictionary")
        force_debug(f"Item keys: {item.keys()}")
        return None

    ticker = item['ticker']
    expiration_date_str = item['expiration_date']
    force_debug(f"Starting to generate trade chart for {ticker}, expiration: {expiration_date_str}")
    
    if not GENERATE_CHARTS:
        force_debug(f"Chart generation is disabled. Skipping {item['ticker']}")
        return None

    try:
        expiration_date = datetime.strptime(expiration_date_str, '%Y-%m-%d')
        
        force_debug(f"Fetching candles for {ticker}")
        candle_data = fetch_candles_for_ai(ticker, expiration_date)
        
        if candle_data is None or not candle_data['candles']:
            force_debug(f"Failed to fetch candle data for {ticker}")
            return None

        # Convert candle data to DataFrame
        df = pd.DataFrame(candle_data['candles'])
        
        force_debug(f"Raw candle data shape: {df.shape}")
        force_debug(f"Raw candle data columns: {df.columns}")
        force_debug(f"First few rows of raw data:\n{df.head()}")

        if df.empty:
            force_debug(f"No candle data available for {ticker}")
            return None

        df['date'] = pd.to_datetime(df['date'])
        df.set_index('date', inplace=True)
        df = df.sort_index()

        force_debug(f"Full date range in data: {df.index.min()} to {df.index.max()}")

        # Ensure we have 90 days of data
        end_date = df.index.max()
        start_date = end_date - timedelta(days=90)
        df = df[df.index >= start_date]

        # Detect split
        split_date, split_ratio = detect_split(df)

        if split_date and split_ratio:
            force_debug(f"Detected stock split on {split_date} with ratio {split_ratio}:1")
            
            try:
                # Determine if it's a forward split or reverse split
                is_forward_split = split_ratio > 1

                # Adjust historical data (older data)
                mask = df.index < split_date
                adjustment_factor = split_ratio if is_forward_split else 1/split_ratio
                
                df.loc[mask, 'open'] /= adjustment_factor
                df.loc[mask, 'high'] /= adjustment_factor
                df.loc[mask, 'low'] /= adjustment_factor
                df.loc[mask, 'close'] /= adjustment_factor
                df.loc[mask, 'volume'] *= adjustment_factor
                
                force_debug(f"{'Forward' if is_forward_split else 'Reverse'} split detected and adjusted")
                #force_debug(f"Sample of adjusted data:\n{df.head()}\n{df.tail()}")
            except Exception as e:
                force_debug(f"Error adjusting for split: {str(e)}")

        # Get the current price
        current_price = df['close'].iloc[-1]

        # Check if OI data is available
        oi_available = options_chain and any(oi != 0 for oi in options_chain.get('Open Interest', []))

        # Create the combined figure with black background
        plt.style.use('dark_background')
        if oi_available:
            combined_fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(20, 10), facecolor='black', gridspec_kw={'width_ratios': [2, 1]})
        else:
            combined_fig, ax1 = plt.subplots(1, 1, figsize=(20, 10), facecolor='black')

        # Plot price action on ax1 (left subplot)
        ax1.plot(df.index, df['close'], label='Close Price', color='white')

        # Add split annotation if detected
        if split_date and split_ratio:
            ax1.axvline(x=split_date, color='yellow', linestyle='--', alpha=0.7)
            ax1.text(split_date, ax1.get_ylim()[1], f'{split_ratio}:1 Split', 
                    rotation=90, verticalalignment='top', color='yellow')

        # Add volume bars with color coding
        volume_ax = ax1.twinx()
        volume_colors = np.where(df['close'] >= df['open'], 'darkgreen', 'darkred')
        volume_ax.bar(df.index, df['volume'], alpha=0.2, color=volume_colors, label='Volume')
        volume_ax.set_ylabel('Volume', fontsize=8, color='gray')
        volume_ax.tick_params(axis='y', labelsize=6, colors='gray')
            
        # Add short and long strikes
        try:
            short_strike = clean_price(item['short_strike'])
            long_strike = clean_price(item['long_strike'])
            force_debug(f"Cleaned short strike: {short_strike}, long strike: {long_strike}")
        except ValueError as e:
            force_debug(f"Error cleaning strike prices: {e}")
            return None
        
        ax1.axhline(y=short_strike, color='r', linestyle='--', label=f'Short Strike: ${short_strike:.2f}')
        ax1.axhline(y=long_strike, color='g', linestyle='--', label=f'Long Strike: ${long_strike:.2f}')

        # Add max pain
        if max_pain is not None and oi_available:
            force_debug(f"Max pain type: {type(max_pain)}, value: {max_pain}")
            try:
                max_pain = clean_price(max_pain)
                ax1.axhline(y=max_pain, color=max_pain_color, linestyle=max_pain_style, label=f'Max Pain: ${max_pain:.2f}')
            except ValueError as e:
                force_debug(f"Error cleaning max pain: {e}")

        # Find and add the four strikes with highest open interest
        if oi_available:
            all_options = [
                {'Strike': clean_price(strike), 'Open Interest': int(oi)}
                for strike, oi in zip(options_chain['Strike'], options_chain['Open Interest'])
            ]
            top_oi_strikes = sorted(all_options, key=lambda x: x['Open Interest'], reverse=True)[:4]
            
            for i, strike_data in enumerate(top_oi_strikes):
                strike = strike_data['Strike']
                ax1.axhline(y=strike, color=high_oi_colors[i], linestyle='-.', alpha=0.7, 
                            label=f"High OI: ${strike:.2f} (OI: {strike_data['Open Interest']})")

        force_debug("Formatting price chart...")
        # Formatting price chart
        ax1.set_title(f"{ticker} - Analysis Chart - Current: ${current_price:.2f}", fontsize=10, color='white')
        ax1.set_xlabel('Date', fontsize=8, color='white')
        ax1.set_ylabel('Price', fontsize=8, color='white')
        ax1.tick_params(axis='both', which='major', labelsize=6, colors='white')
        
        # Update legend handling
        if oi_available:
            ax1.legend(loc='upper left', fontsize=8.64, bbox_to_anchor=(0.02, 0.98))
        else:
            handles, labels = ax1.get_legend_handles_labels()
            oi_keywords = ['Open Interest', 'Max Pain', 'High OI']
            handles = [h for h, l in zip(handles, labels) if not any(keyword in l for keyword in oi_keywords)]
            labels = [l for l in labels if not any(keyword in l for keyword in oi_keywords)]
            ax1.legend(handles, labels, loc='upper left', fontsize=8.64, bbox_to_anchor=(0.02, 0.98))

        ax1.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d'))
        ax1.xaxis.set_major_locator(mdates.WeekdayLocator(byweekday=mdates.MO))
        plt.setp(ax1.xaxis.get_majorticklabels(), rotation=45, ha='right')

        # Set colors for better visibility on dark background
        ax1.set_facecolor('black')
        ax1.tick_params(colors='white')
        ax1.xaxis.label.set_color('white')
        ax1.yaxis.label.set_color('white')
        ax1.title.set_color('white')

        # Calculate y-axis limits based on price action, strikes, and max pain
        price_min = df['low'].min()
        price_max = df['high'].max()

        # Include the four highest open interest strikes in the y-axis range calculation if available
        high_oi_strikes = [strike_data['Strike'] for strike_data in top_oi_strikes] if oi_available else []

        # Align y-axis limits for both charts
        y_min = min(price_min, short_strike, long_strike, *high_oi_strikes)
        y_max = max(price_max, short_strike, long_strike, *high_oi_strikes)
        if max_pain is not None and oi_available:
            y_min = min(y_min, max_pain)
            y_max = max(y_max, max_pain)

        # Add some padding to the y-axis limits
        y_range = y_max - y_min
        y_min -= y_range * 0.1
        y_max += y_range * 0.1

        force_debug("Generating Open Interest chart...")
        # Generate the Open Interest chart if data is available
        if oi_available:
            generate_rotated_open_interest_chart(options_chain, current_price, max_pain, ax2, expiration_date_str, y_min, y_max, top_oi_strikes, short_strike, long_strike)

            # Set the y-axis limits for both charts
            ax1.set_ylim(y_min, y_max)
            ax2.set_ylim(y_min, y_max)

            # Prepare ax2 for the rotated open interest chart
            ax2.set_title(f'Open Interest Distribution - Expiration: {expiration_date_str}', fontsize=10, color='white')
            ax2.set_xlabel('Open Interest', fontsize=8, color='white')
            ax2.set_ylabel('Strike Price', fontsize=8, color='white')
            ax2.tick_params(axis='both', which='major', labelsize=6, colors='white')
        else:
            # Set the y-axis limits for the single chart
            ax1.set_ylim(y_min, y_max)

        plt.tight_layout()
        
        force_debug("Saving chart to temporary file...")
        # Instead of returning base64 encoded string, save to a temp file
        with tempfile.NamedTemporaryFile(delete=False, suffix='.png') as temp_file:
            plt.savefig(temp_file.name, format='png', dpi=300, bbox_inches='tight')
            plt.close(combined_fig)
            force_debug(f"Chart saved to {temp_file.name}")
            return temp_file.name  # Return the file path instead of image data
            
    except Exception as e:
        force_debug(f"Error in generate_trade_chart for {ticker}: {str(e)}")
        force_debug(traceback.format_exc())
        return None


def generate_rotated_open_interest_chart(options_chain, current_price, max_pain, ax, expiration_date, y_min, y_max, top_oi_strikes, short_strike, long_strike):
    #logging.debug("Generating rotated open interest chart")
    if not isinstance(options_chain, dict):
        logging.error(f"Unexpected options_chain type: {type(options_chain)}")
        return

    calls = []
    puts = []
    for i in range(len(options_chain['Symbol'])):
        option = {key: options_chain[key][i] for key in options_chain.keys()}
        if option['Option Side'].lower() == 'call':
            calls.append(option)
        elif option['Option Side'].lower() == 'put':
            puts.append(option)

    call_strikes = [clean_price(opt['Strike']) for opt in calls if y_min <= clean_price(opt['Strike']) <= y_max]
    call_oi = [int(opt['Open Interest']) for opt in calls if y_min <= clean_price(opt['Strike']) <= y_max]
    put_strikes = [clean_price(opt['Strike']) for opt in puts if y_min <= clean_price(opt['Strike']) <= y_max]
    put_oi = [int(opt['Open Interest']) for opt in puts if y_min <= clean_price(opt['Strike']) <= y_max]

    # Sort the data by strike price to ensure proper area filling
    call_data = sorted(zip(call_strikes, call_oi))
    put_data = sorted(zip(put_strikes, put_oi))
    
    call_strikes, call_oi = zip(*call_data)
    put_strikes, put_oi = zip(*put_data)
    high_oi_alpha = 0.7 * 0.75  # Original alpha was 0.7, now reduced by 25%

    # Plot area charts for calls and puts
    ax.fill_betweenx(call_strikes, 0, call_oi, alpha=0.3, color='limegreen', label='Calls')
    ax.fill_betweenx(put_strikes, 0, [-oi for oi in put_oi], alpha=0.3, color='red', label='Puts')
    
    # Add lines to emphasize the peaks
    ax.plot(call_oi, call_strikes, color='limegreen', alpha=0.8, linewidth=1)
    ax.plot([-oi for oi in put_oi], put_strikes, color='red', alpha=0.8, linewidth=1)

    ax.axhline(y=current_price, color='white', linestyle='-', label=f'Current Price: ${current_price:.2f}')
    
    if max_pain is not None and isinstance(max_pain, (int, float)):
        ax.axhline(y=max_pain, color=max_pain_color, linestyle=max_pain_style, label=f'Max Pain: ${max_pain:.2f}')

    # Add short and long strikes
    ax.axhline(y=short_strike, color='r', linestyle='--', label=f'Short Strike: ${short_strike:.2f}')
    ax.axhline(y=long_strike, color='g', linestyle='--', label=f'Long Strike: ${long_strike:.2f}')

    # Add high OI lines with reduced opacity
    for i, strike_data in enumerate(top_oi_strikes):
        strike = strike_data['Strike']
        ax.axhline(y=strike, color=high_oi_colors[i], linestyle='-.', alpha=high_oi_alpha, 
                   label=f"High OI: ${strike:.2f} (OI: {strike_data['Open Interest']})")

    ax.set_title(f'Open Interest Distribution - Expiration: {expiration_date.split()[0]}', fontsize=10, color='white')
    ax.set_xlabel('Open Interest', fontsize=8, color='white')
    ax.set_ylabel('Strike Price', fontsize=8, color='white')
    ax.tick_params(axis='both', which='major', labelsize=6, colors='white')
    ax.legend(loc='upper left', fontsize=8.64, bbox_to_anchor=(0.02, 0.98))

    # Set y-axis limits to match the price chart
    ax.set_ylim(y_min, y_max)

    # Debug: Print call and put OI
    force_debug(f"Call OI: {call_oi}")
    force_debug(f"Put OI: {put_oi}")

    # Calculate max_oi
    max_oi = max(max(call_oi, default=0), max(put_oi, default=0))
    force_debug(f"Max OI: {max_oi}")

    # Check if max_oi is zero
    if max_oi == 0:
        force_debug("Warning: max_oi is zero. Setting a default value.")
        max_oi = 1  # Set a default non-zero value

    x_padding = max_oi * 0.1  # 10% padding
    force_debug(f"X-axis limits: ({-max_oi - x_padding}, {max_oi + x_padding})")

    # Set x-axis to symmetric for puts and calls
    ax.set_xlim(-max_oi - x_padding, max_oi + x_padding)

    # Adjust x-axis tick locations and format
    ax.xaxis.set_major_locator(ticker.MaxNLocator(nbins=5))
    ax.xaxis.set_major_formatter(ticker.FuncFormatter(lambda x, p: f'{abs(x):,}'))

    # Add gridlines for better readability
    ax.grid(True, axis='x', linestyle=':', alpha=0.5)
    ax.grid(False, axis='y')

    # Ensure all text elements are white for visibility
    ax.xaxis.label.set_color('white')
    ax.yaxis.label.set_color('white')
    ax.title.set_color('white')
    ax.tick_params(colors='white')

def detect_split(df):
    # Calculate daily returns
    df['return'] = df['close'].pct_change()
    
    # Look for a large change in return that might indicate a split
    split_threshold = 0.4  # Increased threshold to reduce false positives
    potential_splits = df[abs(df['return']) > split_threshold]
    
    if not potential_splits.empty:
        split_date = potential_splits.index[-1]  # Get the most recent potential split date
        pre_split_price = df['close'].loc[:split_date].iloc[-2]  # Price before split
        post_split_price = df['close'].loc[split_date]  # Price at split
        raw_ratio = pre_split_price / post_split_price
        
        # Define common split ratios
        common_ratios = [2, 3, 4, 5, 7, 10, 15, 20, 25, 30, 40, 50, 100]
        reverse_ratios = [1/ratio for ratio in common_ratios]
        all_ratios = common_ratios + reverse_ratios
        
        # Find the closest common ratio
        split_ratio = min(all_ratios, key=lambda x: abs(x - raw_ratio))
        
        # Only consider it a split if it's close to a common ratio
        if abs(split_ratio - raw_ratio) / raw_ratio < 0.1:  # Within 10% of a common ratio
            force_debug(f"Detected potential split on {split_date} with ratio {split_ratio}:1")
            force_debug(f"Raw ratio: {raw_ratio:.2f}, Pre-split price: {pre_split_price:.2f}, Post-split price: {post_split_price:.2f}")
            return split_date, split_ratio
        else:
            force_debug(f"Detected price change on {split_date}, but ratio {raw_ratio:.2f}:1 is not close to a common split ratio")
    
    return None, None
