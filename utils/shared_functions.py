import re
from datetime import datetime, timedelta
import json
import logging
import functools
from anthropic import Anthropic
from openai import OpenAI
from config import Config

USE_ANTHROPIC = False
USE_DEEPSEEK = False
USE_GPT4O_MINI = True
USE_BEDROCK_CLAUDE = True

anthropic_client = Anthropic(api_key=Config.ANTHROPIC_API_KEY)
deepseek_client = OpenAI(api_key=Config.DEEPSEEK_API_KEY, base_url=Config.DEEPSEEK_BASE_URL)
gpt4o_mini_client = OpenAI(api_key=Config.GPT4O_MINI_API_KEY, base_url=Config.GPT4O_MINI_BASE_URL)

def format_analysis_text(text):
    # Remove any prefixes
    text = re.sub(r'^(confidence_score:.*?,\s*)?(analysis:\s*)?', '', text, flags=re.IGNORECASE)
    
    # Split the text into sentences
    sentences = re.split(r'(?<=[.!?])\s+', text)
    
    formatted_paragraphs = []
    current_paragraph = []
    
    for sentence in sentences:
        current_paragraph.append(sentence)
        
        # Start a new paragraph every 2-3 sentences or if it's a long sentence
        if len(current_paragraph) >= 3 or len(sentence) > 100:
            paragraph = ' '.join(current_paragraph)
            
            # Apply formatting
            paragraph = re.sub(r'\b(bullish|bearish)\b', r'**\1**', paragraph, flags=re.IGNORECASE)
            paragraph = re.sub(r'(\d+(\.\d+)?%)', r'**\1**', paragraph)
            paragraph = re.sub(r'(\$\d+(\.\d+)?)', r'**\1**', paragraph)
            
            formatted_paragraphs.append(paragraph)
            current_paragraph = []
    
    # Add any remaining sentences as a final paragraph
    if current_paragraph:
        paragraph = ' '.join(current_paragraph)
        paragraph = re.sub(r'\b(bullish|bearish)\b', r'**\1**', paragraph, flags=re.IGNORECASE)
        paragraph = re.sub(r'(\d+(\.\d+)?%)', r'**\1**', paragraph)
        paragraph = re.sub(r'(\$\d+(\.\d+)?)', r'**\1**', paragraph)
        formatted_paragraphs.append(paragraph)
    
    # Join paragraphs with double line breaks
    formatted_text = '\n\n'.join(formatted_paragraphs)
    return formatted_text.strip()

def parse_ai_response(response_text, model_name):
    logging.info(f"Raw {model_name} response (first 500 chars): {response_text[:500]}...")
    
    try:
        # Clean the response text
        cleaned_response = clean_json_string(response_text)
        logging.info(f"Cleaned {model_name} response (first 500 chars): {cleaned_response[:500]}...")
        
        # Try to parse the JSON
        parsed = json.loads(cleaned_response)
        
        if not isinstance(parsed, dict):
            raise ValueError(f"Parsed {model_name} response is not a dictionary. Type: {type(parsed)}")
        
        # Extract and validate required fields
        confidence_score = parsed.get('confidence_score')
        emoji_recommendation = parsed.get('emoji_recommendation')
        analysis = parsed.get('analysis')
        category_scores = parsed.get('category_scores', {})
        
        # Validate confidence score
        if confidence_score is not None:
            try:
                confidence_score = int(confidence_score)
            except ValueError:
                logging.warning(f"Invalid confidence_score from {model_name}: {confidence_score}. Setting to 0.")
                confidence_score = 0
        else:
            confidence_score = 0
        
        # Validate emoji recommendation
        if emoji_recommendation not in ['👍', '👎']:
            logging.warning(f"Invalid emoji_recommendation from {model_name}: {emoji_recommendation}. Setting to 'N/A'")
            emoji_recommendation = 'N/A'
        
        # Validate analysis
        if not isinstance(analysis, str) or not analysis.strip():
            logging.warning(f"Analysis from {model_name} is empty or not a string")
            analysis = f"No analysis provided by {model_name}"
        
        # Validate category scores
        valid_categories = [
            "market_conditions_technical",
            "fundamental_analysis",
            "sentiment_analysis",
            "risk_assessment",
            "strategy_execution"
        ]
        category_scores = {cat: category_scores.get(cat, 0) for cat in valid_categories}
        
        result = {
            "model": model_name,
            "confidence_score": confidence_score,
            "emoji_recommendation": emoji_recommendation,
            "analysis": analysis,
            "category_scores": category_scores
        }
        
        logging.info(f"Successfully parsed {model_name} response: {json.dumps(result, indent=2)}")
        return result
    
    except json.JSONDecodeError as e:
        logging.error(f"JSON decode error in {model_name} response: {str(e)}")
    except ValueError as e:
        logging.error(f"Value error in {model_name} response: {str(e)}")
    except Exception as e:
        logging.error(f"Unexpected error parsing {model_name} response: {str(e)}")
    
    # Return a default response in case of any error
    return {
        "model": model_name,
        "confidence_score": 0,
        "emoji_recommendation": "N/A",
        "analysis": f"Error parsing {model_name} response",
        "category_scores": {cat: 0 for cat in valid_categories}
    }


def deepseek_analysis(prompt):
    try:
        response = deepseek_client.chat.completions.create(
            model="deepseek-chat",
            messages=[
                {"role": "system", "content": "You are a helpful assistant skilled in financial analysis and stock market predictions."},
                {"role": "user", "content": prompt},
            ],
            stream=False
        )
        return response.choices[0].message.content
    except Exception as e:
        logging.error(f"Error in DeepSeek analysis: {str(e)}")
        return None

def clean_price(price):
    if isinstance(price, (int, float)):
        return price
    elif isinstance(price, str):
        return float(price.replace('$', '').replace(',', '').strip())
    else:
        raise ValueError(f"Unexpected price type: {type(price)}")

def clean_json_string(json_string):
    # Remove any non-printable characters except for newlines and emojis
    cleaned = re.sub(r'[^\x20-\x7E\n\U0001F600-\U0001F64F\U0001F300-\U0001F5FF\U0001F680-\U0001F6FF\U0001F1E0-\U0001F1FF]', '', json_string)
    
    # Find the first '{' and last '}' to extract the JSON object
    start = cleaned.find('{')
    end = cleaned.rfind('}')
    
    if start != -1 and end != -1 and start < end:
        return cleaned[start:end+1]
    else:
        # If no valid JSON object is found, wrap the entire string in curly braces
        return '{' + cleaned + '}'


def force_debug_log(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        original_level = logging.getLogger().level
        logging.getLogger().setLevel(logging.DEBUG)
        try:
            return func(*args, **kwargs)
        finally:
            logging.getLogger().setLevel(original_level)
    return wrapper

@force_debug_log
def parse_earnings_date(earnings_str):
    logging.info(f"Attempting to parse earnings date: {earnings_str}")
    try:
        # Remove any additional info like 'BMO' or 'AMC'
        cleaned_str = re.sub(r'\s*(BMO|AMC).*', '', earnings_str).strip()
        logging.info(f"Cleaned earnings string: {cleaned_str}")
        
        # Try different date formats
        date_formats = ['%b %d', '%b %d %Y', '%Y-%m-%d', '%m/%d/%Y']
        for date_format in date_formats:
            try:
                next_earnings_date = datetime.strptime(cleaned_str, date_format)
                logging.info(f"Successfully parsed date using format: {date_format}")
                break
            except ValueError:
                logging.debug(f"Failed to parse with format: {date_format}")
                continue
        else:
            raise ValueError(f"Unable to parse date: {cleaned_str}")

        # If year is not provided, assume it's this year or next year
        if next_earnings_date.year == 1900:
            current_year = datetime.now().year
            next_earnings_date = next_earnings_date.replace(year=current_year)
            if next_earnings_date < datetime.now():
                next_earnings_date = next_earnings_date.replace(year=current_year + 1)
            logging.info(f"Adjusted year: {next_earnings_date}")

        days_to_er = (next_earnings_date - datetime.now()).days
        logging.info(f"Calculated days to earnings: {days_to_er}")

        return next_earnings_date, days_to_er

    except Exception as e:
        logging.error(f"Error parsing earnings date: {earnings_str}. Error: {str(e)}")
        return None, None

def remove_urls(text):
    return re.sub(r'http\S+', '[URL removed]', text)

def sanitize_message(message, max_length=100):
    sanitized = remove_urls(message)
    sanitized = re.sub(r'[^\w\s]', '', sanitized)
    sanitized = ' '.join(sanitized.split())
    return sanitized[:max_length] + ('...' if len(sanitized) > max_length else '')

def estimate_token_count(text):
    return len(text.split())

def estimate_cost(prompt, anthropic_response, deepseek_response, gpt4o_mini_response):
    input_tokens = estimate_token_count(prompt)
    total_cost = 0

    if USE_ANTHROPIC:
        anthropic_output_tokens = estimate_token_count(anthropic_response)
        anthropic_cost = ((input_tokens / 1_000_000) * 3) + ((anthropic_output_tokens / 1_000_000) * 15)
        total_cost += anthropic_cost

    if USE_DEEPSEEK:
        deepseek_output_tokens = estimate_token_count(deepseek_response)
        deepseek_cost = ((input_tokens / 1_000_000) * 0.002) + ((deepseek_output_tokens / 1_000_000) * 0.002)
        total_cost += deepseek_cost

    if USE_GPT4O_MINI:
        gpt4o_mini_output_tokens = estimate_token_count(gpt4o_mini_response)
        gpt4o_mini_cost = ((input_tokens / 1_000_000) * 0.15) + ((gpt4o_mini_output_tokens / 1_000_000) * 0.6)
        total_cost += gpt4o_mini_cost

    return total_cost

def deepseek_analysis(prompt):
    try:
        response = deepseek_client.chat.completions.create(
            model="deepseek-chat",
            messages=[
                {"role": "system", "content": "You are a helpful assistant skilled in financial analysis and stock market predictions."},
                {"role": "user", "content": prompt},
            ],
            stream=False
        )
        if response.choices and response.choices[0].message:
            return response.choices[0].message.content
        else:
            logging.error("DeepSeek response is empty or in an unexpected format")
            return None
    except Exception as e:
        logging.error(f"Error in DeepSeek analysis: {str(e)}")
        return None

def gpt4o_mini_analysis(prompt, gpt4o_mini_client):
    try:
        response = gpt4o_mini_client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[
                {"role": "system", "content": "You are a helpful assistant skilled in financial analysis and stock market predictions."},
                {"role": "user", "content": prompt},
            ],
            max_tokens=4000  # Adjust as needed
        )
        return response.choices[0].message.content
    except Exception as e:
        logging.error(f"Error in GPT-4o mini analysis: {str(e)}")
        return None


def determine_combined_emoji(emoji_recommendations):
    """
    Determine the combined emoji based on multiple recommendations.
    
    :param emoji_recommendations: List of emoji recommendations from different models
    :return: Combined emoji (👍 or 👎)
    """
    thumbs_up_count = emoji_recommendations.count("👍")
    thumbs_down_count = emoji_recommendations.count("👎")
    return "👍" if thumbs_up_count > thumbs_down_count else "👎"