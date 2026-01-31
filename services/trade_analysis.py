import logging
import json
import re
import sys
from services.market_data import fetch_stock_price, fetch_options_chain, fetch_next_earnings, fetch_news_data
from services.indicators import fetch_and_calculate_indicators
from services.ai import (
    fetch_candles_for_ai, google_search, analyze_sentiment,
    calculate_put_call_ratio, calculate_max_pain, generate_oi_distribution,
    get_notable_strikes, get_iv_summary, fetch_reddit_sentiment,
    fetch_stocktwits_sentiment, fetch_finviz_data, clean_finviz_data, format_finviz_data, parse_ai_response, process_news_data
)
from config import Config
import os
from services.chart_generator import generate_trade_chart, GENERATE_CHARTS
from anthropic import Anthropic, HUMAN_PROMPT, AI_PROMPT
import base64
import time
from tenacity import retry, stop_after_attempt, wait_exponential
from services.logging_utils import suppress_logging
from datetime import datetime, timedelta
from openai import OpenAI
from sync_to_sheets import process_analysis_result
from services.safety_score import calculate_safety_score
import functools
import textwrap
from services.earnings_utils import format_earnings_info
from services.trade_metrics import calculate_initial_trade_metrics, calculate_trade_metrics
from utils.shared_functions import (
    format_analysis_text, parse_ai_response, clean_price,
    force_debug_log, parse_earnings_date, remove_urls, sanitize_message,
    estimate_token_count, estimate_cost, deepseek_analysis, gpt4o_mini_analysis,
    determine_combined_emoji
)

# Analysis Configuration Flags
PERFORM_GOOGLE_SEARCH = True
ANALYZE_SENTIMENT = True
FETCH_STOCKTWITS_SENTIMENT = True
FETCH_REDDIT_SENTIMENT = True
FETCH_STOCK_PRICE = True
FETCH_INDICATORS = True
FETCH_CANDLE_DATA = True
FETCH_OPTIONS_CHAIN = True
FETCH_FINVIZ_DATA = True
CALCULATE_MAX_PAIN = True
GENERATE_OI_DISTRIBUTION = True
GET_NOTABLE_STRIKES = True
GET_IV_SUMMARY = True
GENERATE_CHART = True
CALCULATE_TRADE_METRICS = True

USE_ANTHROPIC = False
USE_DEEPSEEK = False
USE_GPT4O_MINI = True
USE_BEDROCK_CLAUDE = True

anthropic_client = Anthropic(api_key=Config.ANTHROPIC_API_KEY)
deepseek_client = OpenAI(api_key=Config.DEEPSEEK_API_KEY, base_url=Config.DEEPSEEK_BASE_URL)
gpt4o_mini_client = OpenAI(api_key=Config.GPT4O_MINI_API_KEY, base_url=Config.GPT4O_MINI_BASE_URL)


@force_debug_log
def comprehensive_trade_analysis(item):
    logger = logging.getLogger(__name__)
    logger.info(f"Starting comprehensive_trade_analysis for ticker: {item.get('ticker', 'Unknown')}")
    #logger.debug(f"Received item for analysis: {json.dumps(item, indent=2)}")
    required_fields = ['ticker', 'side', 'short_strike', 'long_strike', 'expiration_date']
    for field in required_fields:
        if field not in item or not item[field]:
            logger.error(f"Required field '{field}' is missing or empty for {item.get('ticker', 'Unknown')}")
            return {'error': f"Required field '{field}' is missing or empty"}

    # Add this check for stock_price
    if 'stock_price' not in item or not item['stock_price']:
        logger.warning(f"Stock price is missing for {item['ticker']}. Will attempt to fetch it.")

    try:
        # Check if calculated_metrics is present, if not, calculate it
        if 'calculated_metrics' not in item or 'formatted_metrics' not in item:
            logger.info("Calculating metrics as they were not provided in the input")
            calculated_metrics, formatted_metrics = calculate_initial_trade_metrics(
                item['ticker'],
                item.get('stock_price'),  # Use .get() in case stock_price is not provided
                item['side'],
                item['short_strike'],
                item['long_strike'],
                item['expiration_date']
            )
            item['calculated_metrics'] = calculated_metrics
            item['formatted_metrics'] = formatted_metrics
        
        calculated_metrics = item['calculated_metrics']
        formatted_metrics = item['formatted_metrics']
        
        ticker = calculated_metrics['ticker']
        
        if FETCH_STOCK_PRICE:
            try:
                logger.info("Fetching stock price...")
                stock_price = item.get('stock_price')
                if stock_price is None or stock_price == '':
                    # If stock_price is not in the item, try to get it from calculated_metrics
                    stock_price = calculated_metrics.get('stock_price')
                
                if stock_price is not None and stock_price != '':
                    stock_price = float(stock_price)
                    logger.info(f"Stock price fetched: {stock_price}")
                else:
                    raise ValueError("Stock price is missing or empty")
                
                # Add this line to ensure stock_price is always in the item dictionary
                item['stock_price'] = stock_price
            except Exception as e:
                logger.error(f"Error fetching stock price for {ticker}: {str(e)}")
                return {'error': f"Failed to fetch stock price for {ticker}: {str(e)}"}
        else:
            stock_price = calculated_metrics.get('stock_price')
            logger.info(f"Using provided stock price: {stock_price}")
            # Also add this line here
            item['stock_price'] = stock_price

        if FETCH_INDICATORS:
            try:
                logger.info("Fetching indicators...")
                trend, rsi, latest_change = fetch_and_calculate_indicators(ticker)
                if trend is None or rsi is None or latest_change is None:
                    raise ValueError(f"Failed to fetch indicators for {ticker}")
                logger.info(f"Indicators fetched: trend={trend}, rsi={rsi}, latest_change={latest_change}")
            except Exception as e:
                logger.error(f"Error fetching indicators for {ticker}: {str(e)}")
                trend, rsi, latest_change = "Unknown", 0, 0
        else:
            trend, rsi, latest_change = "Unknown", 0, 0
            logger.info("Skipping indicators fetch")

        rsi_value = rsi if rsi is not None else 'N/A'
        supertrend_value = trend if trend is not None else 'N/A'

        if FETCH_CANDLE_DATA:
            try:
                logger.info("Fetching candle data...")
                expiration_date = datetime.strptime(item['expiration_date'], '%Y-%m-%d')
                candle_data = fetch_candles_for_ai(ticker, expiration_date)
                if candle_data is None:
                    raise ValueError(f"Failed to fetch candle data for {ticker}")
                logger.info("Candle data fetched successfully")
            except Exception as e:
                logger.error(f"Error fetching candle data for {ticker}: {str(e)}")
                return {'error': f"Failed to fetch candle data for {ticker}: {str(e)}"}
        else:
            candle_data = {}
            logger.info("Skipping candle data fetch")

        if FETCH_OPTIONS_CHAIN:
            try:
                logger.info("Fetching options chain...")
                options_chain, _, _ = fetch_options_chain(ticker, item['expiration_date'])
                if options_chain is None:
                    raise ValueError(f"Failed to fetch options chain for {ticker}")
                logger.info("Options chain fetched successfully")
            except Exception as e:
                logger.error(f"Error fetching options chain for {ticker}: {str(e)}")
                return {'error': f"Failed to fetch options chain for {ticker}: {str(e)}"}
        else:
            options_chain = {}
            logger.info("Skipping options chain fetch")
            
        if ANALYZE_SENTIMENT:
            try:
                logger.info("Analyzing sentiment...")
                sentiment = round(analyze_sentiment(ticker), 2)
                logger.info(f"Sentiment analyzed: {sentiment}")
            except Exception as e:
                logger.error(f"Error analyzing sentiment for {ticker}: {str(e)}")
                sentiment = 0
        else:
            sentiment = 0
            logger.info("Skipping sentiment analysis")

        if FETCH_REDDIT_SENTIMENT:
            try:
                reddit_sentiment = fetch_reddit_sentiment(ticker, num_posts=10)
                reddit_posts = []
                for post in reddit_sentiment['sample_posts'][:15]:
                    title = post['title']
                    if title.startswith(ticker + " "):
                        title = title[len(ticker):].strip()
                    # Directly append the sanitized message without wrapping
                    reddit_posts.append(f"{sanitize_message(title)} (Score: {post['score']:.2f})")
                
                reddit_section = f"""Reddit Sentiment: {reddit_sentiment['sentiment']} (Score: {reddit_sentiment['score']:.2f})
        Sample Reddit Posts:
        {chr(10).join(reddit_posts)}"""  # Removed indentation
            except Exception as e:
                logger.error(f"Error fetching Reddit sentiment for {ticker}: {str(e)}")
                reddit_section = "Reddit Sentiment: Not available"
        else:
            reddit_section = "Reddit Sentiment: Not fetched"

        # Same modification for stocktwits_messages
        if FETCH_STOCKTWITS_SENTIMENT:
            try:
                stocktwits_sentiment = fetch_stocktwits_sentiment(ticker, num_messages=10)
                stocktwits_messages = []
                for msg in stocktwits_sentiment['sample_messages'][:15]:
                    cleaned_msg = re.sub(f'^{ticker}\s*', '', msg, flags=re.IGNORECASE).strip()
                    stocktwits_messages.append(f"{sanitize_message(cleaned_msg)}")
                
                stocktwits_section = f"""StockTwits Sentiment: {stocktwits_sentiment['sentiment']} (Score: {stocktwits_sentiment['score']:.2f})
        Sample StockTwits Messages:
        {chr(10).join(stocktwits_messages)}"""  # Removed indentation
            except Exception as e:
                logger.error(f"Error fetching StockTwits sentiment for {ticker}: {str(e)}")
                stocktwits_section = "StockTwits Sentiment: Not available"
        else:
            stocktwits_section = "StockTwits Sentiment: Not fetched"

        if FETCH_FINVIZ_DATA:
            try:
                logger.info(f"Fetching Finviz data for {ticker}")
                finviz_data = fetch_finviz_data(ticker)
                #logger.info(f"Finviz data fetched for {ticker}: {finviz_data}")
            except Exception as e:
                logger.error(f"Error fetching Finviz data for {ticker}: {str(e)}")
                finviz_data = {}
        else:
            finviz_data = {}
            logger.info("Skipping Finviz data fetch")

        # Process earnings data
        next_earnings_date = None
        days_to_er = None
        if FETCH_FINVIZ_DATA and 'Earnings' in finviz_data:
            earnings_str = finviz_data['Earnings']
            logger.info(f"Earnings string from Finviz: {earnings_str}")
            next_earnings_date, days_to_er = parse_earnings_date(earnings_str)
            if next_earnings_date:
                logger.info(f"Parsed next earnings date: {next_earnings_date.strftime('%Y-%m-%d')}, Days to ER: {days_to_er}")
            else:
                logger.warning(f"Could not determine next earnings date from: {earnings_str}")
        else:
            logger.warning("No 'Earnings' key found in Finviz data or Finviz data fetch skipped")

        if CALCULATE_MAX_PAIN:
            try:
                max_pain = calculate_max_pain(options_chain)
                if max_pain is not None and isinstance(max_pain, (int, float)):
                    logger.info(f"Max pain calculated: {max_pain}")
                else:
                    logger.warning(f"Unexpected max_pain value: {max_pain}")
                    max_pain = None
            except Exception as e:
                logger.error(f"Error calculating max pain for {ticker}: {str(e)}")
                max_pain = None
        else:
            max_pain = None
            logger.info("Skipping max pain calculation")

        if GENERATE_OI_DISTRIBUTION:
            try:
                oi_distribution = generate_oi_distribution(options_chain)
                logger.info("OI distribution generated")
            except Exception as e:
                logger.error(f"Error generating OI distribution for {ticker}: {str(e)}")
                oi_distribution = {}
        else:
            oi_distribution = {}
            logger.info("Skipping OI distribution generation")

        if GET_NOTABLE_STRIKES:
            try:
                notable_strikes = get_notable_strikes(options_chain)
                logger.info("Notable strikes identified")
            except Exception as e:
                logger.error(f"Error identifying notable strikes for {ticker}: {str(e)}")
                notable_strikes = {}
        else:
            notable_strikes = {}
            logger.info("Skipping notable strikes identification")

        if GET_IV_SUMMARY:
            try:
                iv_summary = get_iv_summary(options_chain)
                logger.info("IV summary generated")
                
                if 'atm_iv' in iv_summary:
                    average_iv = iv_summary['atm_iv']
                    logger.info(f"Using ATM IV: {average_iv}")
                else:
                    try:
                        average_iv = (iv_summary['calls_iv'] + iv_summary['puts_iv']) / 2
                        logger.info(f"Using average of calls and puts IV: {average_iv}")
                    except (KeyError, TypeError):
                        logger.warning("Could not calculate average IV from iv_summary")
                        average_iv = None
            except Exception as e:
                logger.error(f"Error generating IV summary for {ticker}: {str(e)}")
                iv_summary = {}
                average_iv = None
        else:
            iv_summary = {}
            average_iv = None
            logger.info("Skipping IV summary generation")

        # Initialize the result dictionary
        result = {}

        if FETCH_FINVIZ_DATA:
            try:
                finviz_data_formatted = format_finviz_data(finviz_data)
                logger.info("Finviz data formatted")
            except Exception as e:
                logger.error(f"Error formatting Finviz data for {ticker}: {str(e)}")
                finviz_data_formatted = {}
            finviz_section = "Finviz Data:\n" + finviz_data_formatted if finviz_data_formatted else "Finviz Data: Not available"
        else:
            finviz_section = "Finviz Data: Not available"

        try:
            short_strike = clean_price(item['short_strike'])
            long_strike = clean_price(item['long_strike'])
            max_loss = abs(float(short_strike) - float(long_strike))
        except ValueError as e:
            logger.error(f"Error cleaning price: {e}")
            return {'error': str(e)}
            
        calls_oi = {}
        puts_oi = {}
        if GENERATE_OI_DISTRIBUTION and oi_distribution:
            if 'calls_oi_percentage' in oi_distribution and oi_distribution['calls_oi_percentage']:
                calls_oi = {k: round(float(v), 2) for k, v in sorted(oi_distribution['calls_oi_percentage'].items(), key=lambda x: float(x[1]), reverse=True)[:5]}
            else:
                logger.warning(f"No calls OI percentage data available for {ticker}")

            if 'puts_oi_percentage' in oi_distribution and oi_distribution['puts_oi_percentage']:
                puts_oi = {k: round(float(v), 2) for k, v in sorted(oi_distribution['puts_oi_percentage'].items(), key=lambda x: float(x[1]), reverse=True)[:5]}
            else:
                logger.warning(f"No puts OI percentage data available for {ticker}")
        else:
            logger.warning(f"No OI distribution data available for {ticker}")

        current_date = datetime.now()
        put_call_ratio = calculate_put_call_ratio(options_chain) if FETCH_OPTIONS_CHAIN else None

        if CALCULATE_TRADE_METRICS:
            try:
                calculated_metrics, formatted_metrics = calculate_initial_trade_metrics(
                    item['ticker'],
                    item['stock_price'],
                    item['side'],
                    item['short_strike'],
                    item['long_strike'],
                    item['expiration_date']
                )
                trade_metrics = calculate_trade_metrics(calculated_metrics)
                
                logger.info(f"Trade metrics calculated: {trade_metrics}")
                atm_iv = calculated_metrics.get('atm_iv')
                composite_score = calculated_metrics.get('composite_score')
                
                # Fetch the safety score and update the composite score
                safety_data = calculate_safety_score(item['ticker'])
                transformed_safety_score = safety_data['transformed_score'] if safety_data else 1.0
                
                if composite_score is not None:
                    composite_score = composite_score * transformed_safety_score
                    composite_score = round(composite_score, 1)
                
                logger.info(f"ATM IV: {atm_iv}, Updated Composite Score: {composite_score}")
                
                # Update calculated_metrics and formatted_metrics with the new composite score
                calculated_metrics['composite_score'] = composite_score
                formatted_metrics['composite_score'] = f"{composite_score:.1f}"
                
                # Update item with formatted metrics for display
                item.update(formatted_metrics)
                
            except Exception as e:
                logger.error(f"Error calculating trade metrics: {e}")
                atm_iv = None
                composite_score = None
                trade_metrics = {}
        else:
            atm_iv = None
            composite_score = None
            trade_metrics = {}
            logger.info("Skipping trade metrics calculation")

        # Fetch and process news data
        news_data = fetch_news_data(ticker)
        processed_news = process_news_data(ticker, news_data)

        if processed_news:
            headlines = processed_news['headlines'][:20]  # Get up to 20 headlines
            formatted_headlines = []
            for i, headline in enumerate(headlines, 1):
                # Directly append the sanitized headline without wrapping
                formatted_headlines.append(f"{i}. {sanitize_message(headline)}")
            
            news_section = f"""
        Recent News Headlines:
        {chr(10).join(formatted_headlines)}

        News Sentiment: {processed_news['sentiment']:.2f}
        """
        else:
            news_section = "No recent news data available."

        expiration_date = datetime.strptime(item['expiration_date'], '%Y-%m-%d')
        hours_until_expiration = int((expiration_date - current_date).total_seconds() / 3600)
        earnings_within_two_weeks = days_to_er is not None and 0 <= days_to_er <= 14

        expiration_warning = ""
        if hours_until_expiration < 200:
            expiration_warning = f"Hours Until Expiration: {hours_until_expiration}\nNote: This trade has less than 200 hours until expiration, which may increase time decay and overall risk."

        earnings_strategy = ""
        if earnings_within_two_weeks:
            earnings_strategy = "The trader understands that earnings are upcoming, and is looking to open a position before the report and hold until afterwards, in order to benefit from the volatility crush. With this in mind, the trader would benefit greater from a company which has an ER date very close to the Friday of expiration, since that would allow the trader to open the trade just at the moment before the ER is announced, giving the trade less time to move against them. Shorter holding periods are seen as beneficial when making directional plays around earnings with extremely out of the money strikes."
        
        prompt = f"""
        {"Perform a comprehensive analysis of the following bullish put credit spread trade:" if 'p' in item['side'].lower() else "Perform a comprehensive analysis of the following bearish call credit spread trade:"}
        Current Date: {current_date}
        Ticker: {ticker}
        Trade Setup:
        Trade: {item['side']} Credit Spread
        Short Strike: {item['short_strike']}
        Long Strike: {item['long_strike']}
        Expiration: {item['expiration_date']}
        {expiration_warning}
        {earnings_strategy}
        POP: {item['pop']}
        ROR: {item['ror']}

        Current Market Data:
        {f"Stock Price: ${stock_price:.2f}" if FETCH_STOCK_PRICE else ""}
        {f"Trend: {trend}" if FETCH_INDICATORS else ""}
        {f"RSI: {rsi:.2f}" if FETCH_INDICATORS else ""}
        {f"Latest Change: {latest_change:.2f}%" if FETCH_INDICATORS else ""}
        {f"Open Interest Distribution (Top 5 for each):" if GENERATE_OI_DISTRIBUTION else ""}
        {f"Calls: {json.dumps(calls_oi, indent=2)}" if GENERATE_OI_DISTRIBUTION else ""}
        {f"Puts: {json.dumps(puts_oi, indent=2)}" if GENERATE_OI_DISTRIBUTION else ""}
        {f"Notable Strike Prices:" if GET_NOTABLE_STRIKES else ""}
        {f"Highest OI: {json.dumps(notable_strikes['highest_oi_strikes'], indent=2)}" if GET_NOTABLE_STRIKES else ""}
        {f"Highest Volume: {json.dumps(notable_strikes['highest_volume_strikes'], indent=2)}" if GET_NOTABLE_STRIKES else ""}

        {f"Options Chain Summary:" if FETCH_OPTIONS_CHAIN else ""}
        {f"Put/Call Ratio: {put_call_ratio:.2f}" if FETCH_OPTIONS_CHAIN else ""}
        {f"IV Summary: {json.dumps(iv_summary, indent=2)}" if GET_IV_SUMMARY else ""}

        {f"Historical Candle Data Summary:" if FETCH_CANDLE_DATA else ""}
        {f"Period: {candle_data['summary']['period']}" if FETCH_CANDLE_DATA else ""}
        {f"Resolution: {candle_data['summary']['resolution']}" if FETCH_CANDLE_DATA else ""}
        {f"Latest Close: ${candle_data['summary']['latest_close']}" if FETCH_CANDLE_DATA else ""}
        {f"Highest High: ${candle_data['summary']['highest_high']}" if FETCH_CANDLE_DATA else ""}
        {f"Lowest Low: ${candle_data['summary']['lowest_low']}" if FETCH_CANDLE_DATA else ""}
        {f"Average Volume: {candle_data['summary']['avg_volume']}" if FETCH_CANDLE_DATA else ""}
        {f"Last 5 Candles:" if FETCH_CANDLE_DATA else ""}
        {json.dumps(candle_data['candles'][-5:], indent=2) if FETCH_CANDLE_DATA else ""}
        

        Sentiment Analysis:

        {f"Overall Sentiment Score: {sentiment}" if ANALYZE_SENTIMENT else ""} 

        {reddit_section}

        {stocktwits_section}

        {news_section}

        {finviz_section}

        ...
        
        Based on the comprehensive information provided, conduct a detailed analysis of the trade, including:

        1. A confidence score from 0 to 100, calculated by evaluating the following categories:

        a) Market Conditions and Technical Analysis (0-20 points):
            - Assess technical indicators (trend, RSI, moving averages, etc.)
            - Evaluate general market conditions and their impact on this trade
            {"For bullish trades, higher scores should reflect positive technical signals, such as upward trends and strong support levels, indicating favorable conditions for price increases." if 'p' in item['side'].lower() else "For bearish trades, higher scores should reflect negative technical signals, such as downward trends and resistance levels, indicating favorable conditions for price declines."}

        b) Fundamental Analysis (0-20 points):
            - Review financial health of the underlying asset/company
            - Consider key financial ratios, earnings reports, and growth potential
            {"For bullish trades, higher scores should reflect strong financials, positive earnings growth, and a solid growth outlook, suggesting the company is well-positioned for upward movement." if 'p' in item['side'].lower() else "For bearish trades, higher scores should reflect weak financials, declining earnings, or poor growth prospects, suggesting vulnerability to price decreases."}

        c) Sentiment Analysis (0-20 points):
            - Analyze social media sentiment and news sentiment scores
            - Evaluate potential impact of public sentiment on stock performance
            {"For bullish trades, higher scores should reflect positive sentiment in social media and news, indicating strong investor confidence and potential for price appreciation." if 'p' in item['side'].lower() else "For bearish trades, higher scores should reflect negative sentiment, such as investor pessimism or adverse news, which could contribute to price depreciation."}

        d) Risk Assessment (0-20 points):
            - Identify and evaluate potential risks (market volatility, upcoming events, etc.)
            - Assess the trade's risk/reward ratio and probability of profit (POP)
            {"For bullish trades, higher scores should reflect lower risk levels and a favorable risk/reward ratio, indicating a high probability of profit." if 'p' in item['side'].lower() else "For bearish trades, higher scores should similarly indicate lower risk levels but with a focus on conditions supporting a bearish outlook."}

        e) Trade Strategy and Execution (0-20 points):
            - Analyze the specific setup and strategy (strike choices, expiration, etc.)
            - Evaluate how well the strategy aligns with current market conditions
            {"For bullish trades, higher scores should reflect a well-structured strategy that capitalizes on bullish conditions, such as selecting optimal strikes and expiration dates that align with expected price increases." if 'p' in item['side'].lower() else "For bearish trades, higher scores should reflect a strategy that effectively leverages bearish conditions, optimizing strikes and expiration for anticipated price declines."}

        Total Confidence Score: Sum of all category scores (0-100)
        {"For bullish trades, a higher total score indicates a stronger bullish outlook and higher confidence in the trade's success due to favorable conditions and sentiment." if 'p' in item['side'].lower() else "For bearish trades, a higher total score indicates a stronger bearish outlook and higher confidence in the trade's success given the alignment with negative conditions and sentiment."}

        2. Emoji Recommendation: 👍 if you would take this trade, or 👎 if you would not.

        3. Provide a comprehensive analysis of at least 300 words, addressing:

        a) Detailed explanation of your confidence score and emoji recommendation.
        b) Key considerations for the trader, including risks and opportunities.
        c) In-depth technical analysis using provided data points and indicators.
        d) Fundamental analysis of the underlying asset/company (if applicable).
        e) Summary of sentiment analysis from social media and news sources.
        f) Comparison to typical scenarios for similar options strategies.
        g) Best-case and worst-case scenarios, including price targets/levels to watch.
        h) Actionable recommendations for managing the trade.
        i) An alternative viewpoint challenging your primary analysis.

        Format the response as a JSON object:

        {{
        "category_scores": {{
        "market_conditions_technical": <integer between 0 and 20>,
        "fundamental_analysis": <integer between 0 and 20>,
        "sentiment_analysis": <integer between 0 and 20>,
        "risk_assessment": <integer between 0 and 20>,
        "strategy_execution": <integer between 0 and 20>
        }},
        "confidence_score": <sum of category scores, 0-100>,
        "emoji_recommendation": "<👍 or 👎>",
        "analysis": "<detailed analysis as a single line of text>"
        }}

        IMPORTANT: Avoid special characters, formatting, or line breaks within the JSON structure. The analysis should be a single line of text without newline characters.
        """
                        

        max_retries = 1
        min_word_count = 1
        full_prompt = prompt

        try:
            logger.debug(f"Full AI prompt for {ticker}:\n{prompt}")
            for attempt in range(max_retries):
                try:
                    ai_results = []

                    if USE_ANTHROPIC:
                        anthropic_response = anthropic_client.messages.create(
                            model="claude-3-5-sonnet-20240620",
                            max_tokens=4000,
                            messages=[
                                {"role": "user", "content": prompt}
                            ],
                            timeout=120
                        )
                        anthropic_response_text = anthropic_response.content[0].text
                        anthropic_result = parse_ai_response(anthropic_response_text, "Anthropic")
                        ai_results.append(anthropic_result)

                    if USE_DEEPSEEK:
                        deepseek_response_text = deepseek_analysis(prompt, deepseek_client)
                        deepseek_result = parse_ai_response(deepseek_response_text, "DeepSeek")
                        ai_results.append(deepseek_result)

                    if USE_GPT4O_MINI:
                        gpt4o_mini_response_text = gpt4o_mini_analysis(prompt, gpt4o_mini_client)
                        if gpt4o_mini_response_text:
                            gpt4o_mini_result = parse_ai_response(gpt4o_mini_response_text, "GPT-4o mini")
                            if gpt4o_mini_result:
                                ai_results.append(gpt4o_mini_result)

                    if not ai_results:
                        raise ValueError("No AI models provided valid results. Please check the enabled models and their configurations.")

                    # Combine results
                    valid_confidences = [result.get("confidence_score", 0) for result in ai_results if result.get("confidence_score") is not None]
                    combined_confidence = sum(valid_confidences) // len(valid_confidences) if valid_confidences else 0
                    combined_emoji = determine_combined_emoji([result.get("emoji_recommendation") for result in ai_results if result.get("emoji_recommendation") is not None])
                    combined_analysis = "\n\n".join(
                        result.get('analysis', 'No analysis provided')
                        for result in ai_results
                    )

                    # Combine category scores
                    combined_category_scores = {
                        "market_conditions_technical": 0,
                        "fundamental_analysis": 0,
                        "sentiment_analysis": 0,
                        "risk_assessment": 0,
                        "strategy_execution": 0
                    }
                    for result in ai_results:
                        for category, score in result.get('category_scores', {}).items():
                            combined_category_scores[category] += score

                    # Average out the category scores
                    for category in combined_category_scores:
                        combined_category_scores[category] //= len(ai_results)

                    ai_result = {
                        "confidence_score": combined_confidence,
                        "emoji_recommendation": combined_emoji,
                        "analysis": combined_analysis,
                        "category_scores": combined_category_scores
                    }

                    # Add individual model scores to the result
                    for result in ai_results:
                        ai_result[f"{result['model']}_confidence"] = result.get('confidence_score')

                    logging.debug(f"Parsed AI Result for {ticker}:\n{json.dumps(ai_result, indent=2)}")
                    logging.info(f"AI Confidence Score for {ticker}: {ai_result.get('confidence_score', 'N/A')}")

                    if isinstance(ai_result, dict):
                        result.update(ai_result)
                    else:
                        logger.error(f"Unexpected AI result format: {ai_result}")
                        return {'error': "Unexpected AI result format"}

                    # Log result without chart data
                    log_result = {k: v for k, v in result.items() if k != 'chart_path'}

                    try:
                        estimated_cost = estimate_cost(
                            prompt=prompt,
                            anthropic_response=anthropic_response_text if 'anthropic_response_text' in locals() else "",
                            deepseek_response=deepseek_response_text if 'deepseek_response_text' in locals() else "",
                            gpt4o_mini_response=gpt4o_mini_response_text if 'gpt4o_mini_response_text' in locals() else ""
                        )
                        logger.info(f"Estimated cost of this analysis: ${estimated_cost:.4f}")
                    except Exception as e:
                        logger.error(f"Error estimating cost: {str(e)}")

                    earnings_time = finviz_data.get('Earnings Time', '').lower()
                    if earnings_time == 'before open':
                        earnings_time = "before market open"
                    elif earnings_time == 'after close':
                        earnings_time = "after market close"

                    earnings_info = format_earnings_info(next_earnings_date, earnings_time, days_to_er)

                    analysis_text = result.get('analysis', 'N/A')
                    formatted_analysis = format_analysis_text(analysis_text)

                    analysis_data = {
                        'Date of Analysis': datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        'Ticker': item['ticker'],
                        'Side': item['side'].capitalize(),
                        'Short Strike': item['short_strike'],
                        'Long Strike': item['long_strike'],
                        'Current Stock Price': item.get('stock_price', 'N/A'),
                        'Expiration Date': item['expiration_date'],
                        'Analysis Score': ai_result.get('confidence_score', 'N/A'),
                        'Anthropic Confidence': ai_result.get('Anthropic_confidence', 'N/A'),
                        'DeepSeek Confidence': ai_result.get('DeepSeek_confidence', 'N/A'),
                        'Composite Score': f"{composite_score:.1f}" if composite_score is not None else 'N/A',
                        'Implied Volatility': f"{atm_iv:.4f}" if atm_iv is not None else 'N/A',
                        'Earnings Info': earnings_info,
                        'Next Earnings Date': next_earnings_date.strftime('%Y-%m-%d') if next_earnings_date else 'N/A',
                        'Days to ER': days_to_er if days_to_er is not None else 'N/A',
                        'Analysis Source': 'Command Line',
                        'Category Scores': ai_result['category_scores'],  # Add this line to include category scores
                        'Analysis Text': formatted_analysis,
                        'Max Pain Strike': f"${max_pain:.2f}" if max_pain is not None else 'N/A',
                        'Expected Value': item['ev'],
                        'ROR': item['ror'],
                        'POP': item['pop'],
                        'RSI': rsi_value,
                        'Supertrend': supertrend_value,
                        'Full Prompt': full_prompt,
                        'Category Scores': ai_result['category_scores']  # Add this line to include category scores
                    }

                    result['analysis_completed'] = True
                    result['analysis_data'] = analysis_data

                    return result


                except Exception as e:
                    logger.error(f"Error during Anthropic API call or response parsing: {e}", exc_info=True)
                    if attempt == max_retries - 1:
                        return {'error': str(e)}

            return {'error': "Failed to generate a sufficiently detailed response after multiple attempts"}

        except Exception as e:
            logger.error(f"Unexpected error in comprehensive_trade_analysis: {e}", exc_info=True)
            return None

    except Exception as e:
        logger.error(f"Unexpected error in comprehensive_trade_analysis: {e}", exc_info=True)
        return None


