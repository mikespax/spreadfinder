import requests
import json
import logging
import random
from io import BytesIO
import io
import os
import argparse
from datetime import datetime, timedelta
import boto3
from botocore.exceptions import ClientError
from dotenv import load_dotenv
from sync_to_sheets import process_analysis_result
import time
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


load_dotenv()

logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')
logging.getLogger('boto3').setLevel(logging.WARNING)
logging.getLogger('botocore').setLevel(logging.WARNING)
logging.getLogger('s3transfer').setLevel(logging.WARNING)
logging.getLogger('urllib3').setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

BASE_URL = os.getenv('BASE_URL')

# Global S3 client
s3_client = None

logger.info("Starting AI analysis test script")


# Add this at the top of the file (after imports)
def create_session_with_retries():
    session = requests.Session()
    retries = Retry(
        total=3,  # Total retries
        backoff_factor=1,  # Exponential backoff factor
        status_forcelist=[500, 502, 503, 504]  # Status codes to retry
    )
    session.mount('http://', HTTPAdapter(max_retries=retries))
    session.mount('https://', HTTPAdapter(max_retries=retries))
    return session

def init_s3_client():
    # Hardcoded credentials (for testing only)
    access_key = os.getenv('S3_ACCESS_KEY')
    secret_key = os.getenv('S3_SECRET_KEY')
    region = os.getenv('S3_REGION')
    bucket_name = os.getenv('S3_BUCKET')

    logger.debug(f"S3_ACCESS_KEY: {'*' * len(access_key) if access_key else 'Not found'}")
    logger.debug(f"S3_SECRET_KEY: {'*' * len(secret_key) if secret_key else 'Not found'}")
    logger.debug(f"S3_REGION: {region if region else 'Not found'}")
    logger.debug(f"S3_BUCKET: {bucket_name if bucket_name else 'Not found'}")
    
    if not all([access_key, secret_key, region, bucket_name]):
        logger.error("S3 credentials or bucket name not provided")
        return None

    try:
        client = boto3.client(
            's3',
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region
        )
        # Test the connection by listing buckets
        client.list_buckets()
        logger.info("S3 client initialized successfully")
        return client
    except ClientError as e:
        logger.error(f"Failed to initialize S3 client: {e}")
        return None



def delete_old_files(s3_client, bucket_name, prefix='trade_analysis/', max_age_minutes=10):
    try:
        # Calculate the cutoff time
        cutoff_time = datetime.now() - timedelta(minutes=max_age_minutes)
        
        # List objects in the bucket
        paginator = s3_client.get_paginator('list_objects_v2')
        pages = paginator.paginate(Bucket=bucket_name, Prefix=prefix)
        
        for page in pages:
            for obj in page.get('Contents', []):
                if obj['LastModified'].replace(tzinfo=None) < cutoff_time:
                    s3_client.delete_object(Bucket=bucket_name, Key=obj['Key'])
                    logger.info(f"Deleted {obj['Key']}")
    except ClientError as e:
        logger.error(f"Error deleting old files: {str(e)}")

def test_s3_connection(s3_client):
    if not s3_client:
        logger.error("S3 client not initialized")
        return False

    bucket_name = os.environ.get('S3_BUCKET')
    test_file_name = "test_file.txt"
    test_file_content = b"Hello, S3!"

    try:
        # List buckets
        response = s3_client.list_buckets()
        logger.info(f"S3 connection successful. Found {len(response['Buckets'])} buckets.")
        
        # Check if the bucket exists
        if not any(bucket['Name'] == bucket_name for bucket in response['Buckets']):
            logger.error(f"Bucket {bucket_name} not found.")
            return False

        # Test upload
        s3_client.put_object(Bucket=bucket_name, Key=test_file_name, Body=test_file_content)
        logger.info(f"Successfully uploaded test file to S3: {test_file_name}")
        
        # Test download
        response = s3_client.get_object(Bucket=bucket_name, Key=test_file_name)
        downloaded_content = response['Body'].read()
        if downloaded_content == test_file_content:
            logger.info(f"Successfully downloaded test file from S3: {downloaded_content.decode('utf-8')}")
        else:
            logger.error("Downloaded content does not match uploaded content")
            return False
        
        # Clean up
        s3_client.delete_object(Bucket=bucket_name, Key=test_file_name)
        logger.info(f"Successfully deleted test file from S3: {test_file_name}")
        
        return True
    except ClientError as e:
        logger.error(f"Error during S3 connection test: {str(e)}")
        return False
    finally:
        # Ensure cleanup even if an error occurred
        try:
            s3_client.delete_object(Bucket=bucket_name, Key=test_file_name)
        except:
            pass

def upload_image(image_path, trade, analysis_result, s3_client):
    return upload_to_s3(image_path, trade, analysis_result, s3_client)

def get_random_trade_from_watchlist():
    url = f"{BASE_URL}/get_random_watchlist_trade"
    logger.info(f"Requesting random trade from watchlist: {url}")
    try:
        response = requests.get(url)
        if response.status_code == 200:
            trade = response.json()
            logger.info(f"Successfully retrieved trade: {trade['ticker']}")
            return trade
        else:
            logger.error(f"Failed to get trade from watchlist. Status code: {response.status_code}")
            return None
    except requests.exceptions.RequestException as e:
        logger.error(f"Error making request to get trade from watchlist: {e}")
        return None

def analyze_trade(trade, s3_client):
    url = f"{BASE_URL}/ai/test_ai_analysis"
    logger.info(f"Analyzing trade: {trade['ticker']}")
    
    try:
        # Create session with retries
        session = create_session_with_retries()
        
        # Ensure we're using the correct trade data
        trade_data = trade.copy()
        
        # Handle ROR whether it's a string or float
        ror = trade_data.get('ror', 0)
        if isinstance(ror, str):
            ror = float(ror.strip('%'))
        elif isinstance(ror, float):
            ror = ror
        else:
            logger.warning(f"Unexpected ROR type for {trade_data['ticker']}: {type(ror)}")
            ror = 0.0  # Default to 0 if type is unexpected
        
        # Update the ROR in trade_data
        trade_data['ror'] = f"{ror:.1f}%"
        
        # Clean the stock price
        stock_price = trade_data.get('stock_price') or trade_data.get('current_stock_price')
        if isinstance(stock_price, str):
            trade_data['stock_price'] = float(stock_price.replace('$', '').strip())
        elif isinstance(stock_price, (int, float)):
            trade_data['stock_price'] = float(stock_price)
        else:
            logger.warning(f"Missing or invalid stock price for {trade_data['ticker']}")
            trade_data['stock_price'] = None
        
        # Clean the strike prices
        for key in ['short_strike', 'long_strike']:
            if isinstance(trade_data.get(key), str):
                trade_data[key] = float(trade_data[key].replace('$', '').strip())
        
        # Log the trade data being sent for analysis
        logger.info(f"Trade data being analyzed: {trade_data}")
        
        # Use the session with retries instead of direct requests.post
        response = session.post(
            url, 
            json=trade_data, 
            verify=False, 
            timeout=600
        )
        response.raise_for_status()
        response.raise_for_status()
        result = response.json()
        
        if response.status_code == 200:
            logger.info(f"AI analysis completed for {trade_data['ticker']}")
            
            # Add the ticker to the result if it's missing
            if 'Ticker' not in result:
                result['Ticker'] = trade_data['ticker']
            
            # Verify that the analyzed ticker matches the input ticker
            if result.get('Ticker') != trade_data['ticker']:
                logger.error(f"Mismatch in analyzed ticker. Expected: {trade_data['ticker']}, Got: {result.get('Ticker')}")
                result['Ticker'] = trade_data['ticker']  # Force the correct ticker
            
            # Handle chart data if it exists
            if 'chart_path' in result:
                chart_path = result['chart_path']
                if os.path.exists(chart_path):
                    try:
                        chart_link = upload_image(chart_path, trade_data, result, s3_client)
                        if chart_link:
                            logger.info(f"Generated chart uploaded to S3. Presigned URL: {chart_link}")
                            print(f"View the generated chart for {trade_data['ticker']} here: {chart_link}")
                            print(f"This link will expire in 10 minutes.")
                            result['Chart URL'] = chart_link
                        else:
                            logger.warning(f"Failed to upload chart for {trade_data['ticker']} to S3")
                    except Exception as upload_error:
                        logger.error(f"Error uploading chart for {trade_data['ticker']} to S3: {upload_error}", exc_info=True)
                    finally:
                        os.remove(chart_path)  # Clean up the temporary file
                else:
                    logger.warning(f"Chart file not found for {trade_data['ticker']} at {chart_path}")
            else:
                logger.info(f"No chart generated for {trade_data['ticker']}")
            
            # Process the result, which will update the High Score Trades sheet
            process_analysis_result(result)
            
            return result
        else:
            logger.error(f"Error performing AI analysis for {trade_data['ticker']}: {response.status_code}")
            logger.error(response.text)
            return None
    except requests.exceptions.RequestException as request_error:
        logger.error(f"Error making request for {trade['ticker']}: {request_error}")
        return None
    except Exception as unexpected_error:
        logger.error(f"Unexpected error in analyze_trade for {trade['ticker']}: {unexpected_error}", exc_info=True)
        return None
    finally:
        session.close()  # Clean up the session

def parse_arguments():
    parser = argparse.ArgumentParser(description="Run AI analysis on watchlist trades.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="Run analysis for all watchlist items")
    group.add_argument("--list", action="store_true", help="List all active trade IDs")
    group.add_argument("--trade-ids", nargs='+', type=int, help="Run analysis for specific trade IDs")
    group.add_argument("--random", action="store_true", help="Run analysis for a random trade (default if no flag is provided)")
    group.add_argument("--test-s3", action="store_true", help="Test S3 connection and operations")
    return parser.parse_args()

def get_active_trade_ids():
    url = f"{BASE_URL}/get_active_trade_ids"
    logger.info(f"Requesting active trade IDs from watchlist: {url}")
    try:
        response = requests.get(url)
        if response.status_code == 200:
            trades_info = response.json()
            logger.info(f"Successfully retrieved {len(trades_info)} active trades")
            return trades_info
        else:
            logger.error(f"Failed to get active trade IDs. Status code: {response.status_code}")
            return None
    except requests.exceptions.RequestException as e:
        logger.error(f"Error making request to get active trade IDs: {e}")
        return None

def get_trades_from_watchlist(get_all=False, trade_ids=None):
    if trade_ids:
        trades = []
        for trade_id in trade_ids:
            url = f"{BASE_URL}/ai/get_trade_by_id/{trade_id}"
            logger.info(f"Requesting trade with ID {trade_id}: {url}")
            try:
                response = requests.get(url)
                if response.status_code == 200:
                    trade = response.json()
                    trades.append(trade)
                    logger.info(f"Successfully retrieved trade: {trade['ticker']}")
                else:
                    logger.error(f"Failed to get trade with ID {trade_id}. Status code: {response.status_code}")
            except requests.exceptions.RequestException as e:
                logger.error(f"Error making request for trade ID {trade_id}: {e}")
        return trades
    elif get_all:
        url = f"{BASE_URL}/ai/get_all_potential_trades"
    else:
        url = f"{BASE_URL}/ai/get_random_potential_trade"

    logger.info(f"Requesting trade(s) from potential trades: {url}")
    try:
        response = requests.get(url)
        if response.status_code == 200:
            if not get_all:
                trade = response.json()
                logger.info(f"Successfully retrieved trade: {trade['ticker']}")
                return [trade]  # Return as list for consistency
            else:
                trades = response.json()
                logger.info(f"Successfully retrieved {len(trades)} trades")
                return trades
        else:
            logger.error(f"Failed to get trade(s). Status code: {response.status_code}")
            return None
    except requests.exceptions.RequestException as e:
        logger.error(f"Error making request to get trade(s): {e}")
        return None

def upload_to_s3(image_path, trade, analysis_result, s3_client):
    if not s3_client:
        logger.error("S3 client not initialized")
        return None

    bucket_name = "stickerlight-typebot"  # Hardcoded bucket name
    file_name = os.path.basename(image_path)
    object_name = f"trade_analysis/{trade['ticker']}/{file_name}"

    try:
        s3_client.upload_file(
            image_path, 
            bucket_name, 
            object_name,
            ExtraArgs={'ACL': 'public-read'}  # Add this line
        )
        s3_url = f"https://{bucket_name}.s3.us-east-1.amazonaws.com/{object_name}"
        logger.info(f"Successfully uploaded image to S3: {s3_url}")
        return s3_url
    except ClientError as e:
        logger.error(f"Error uploading to S3: {str(e)}")
        return None



def upload_file_to_s3_with_presigned_url(file_path, bucket_name, object_name, expiration=600):
    """
    Upload a file to an S3 bucket and return a pre-signed URL that expires after the specified time.
    
    :param file_path: File to upload
    :param bucket_name: Bucket to upload to
    :param object_name: S3 object name
    :param expiration: Time in seconds for the pre-signed URL to remain valid
    :return: Pre-signed URL as a string. If error, returns None.
    """
    s3_client = boto3.client('s3')
    try:
        # Upload the file
        s3_client.upload_file(file_path, bucket_name, object_name)
        
        # Generate the pre-signed URL
        url = s3_client.generate_presigned_url('get_object',
                                               Params={'Bucket': bucket_name,
                                                       'Key': object_name},
                                               ExpiresIn=expiration)
    except ClientError as e:
        logging.error(e)
        return None
    
    return url

def test_ai_analysis(analyze_all=False, trade_data=None, s3_client=None):
    logger.info(f"Starting AI analysis test for {'all trades' if analyze_all else 'provided trade data'}")
    
    results = []  # Initialize a list to collect results
    
    if trade_data:
        for trade in trade_data:
            result = analyze_trade(trade, s3_client)
            if result:
                logger.info(f"Analysis for {trade['ticker']}:")
                
                confidence_score = result.get('confidence_score')
                if confidence_score is not None:
                    logger.info(f"Confidence Score: {confidence_score}")
                else:
                    logger.info("Confidence Score: Not available")
                
                analysis = result.get('analysis')
                if analysis:
                    logger.info("Analysis:")
                    if isinstance(analysis, dict):
                        for key, value in analysis.items():
                            logger.info(f"{key}: {value}")
                    elif isinstance(analysis, str):
                        logger.info(analysis)
                    else:
                        logger.info(f"Unexpected analysis format: {type(analysis)}")
                else:
                    logger.info("Analysis: Not available")
                
                # Log any other relevant information from the result
                for key, value in result.items():
                    if key not in ['confidence_score', 'analysis']:
                        logger.info(f"{key}: {value}")
                
                # Append the result to the results list
                results.append(result)
            else:
                logger.warning(f"Analysis failed for {trade['ticker']}")
    else:
        logger.warning("No trade data provided for analysis")
    
    # Return the collected results in a structured format
    return {"data": results}

def main():
    global s3_client
    logger.info("Starting main execution of AI analysis test")
    s3_client = init_s3_client()
    if not s3_client:
        logger.error("Failed to initialize S3 client. Exiting.")
        return

    args = parse_arguments()
    delete_old_files(s3_client, os.environ.get('S3_BUCKET'))

    
    if args.test_s3:
        if test_s3_connection(s3_client):
            print("S3 connection test successful!")
        else:
            print("S3 connection test failed.")
    elif args.list:
        trades_info = get_active_trade_ids()
        if trades_info:
            print("Active Trade IDs and Tickers:")
            for trade in trades_info:
                print(f"ID: {trade['id']} - Ticker: {trade['ticker']}")
        else:
            print("No active trades found or failed to retrieve trade information.")
    elif args.trade_ids:
        test_ai_analysis(trade_ids=args.trade_ids, s3_client=s3_client)
    elif args.all:
        test_ai_analysis(analyze_all=True, s3_client=s3_client)
    else:  # This will run for both --random and no flag
        test_ai_analysis(s3_client=s3_client)
    
    logger.info("Finished main execution of AI analysis test")

if __name__ == "__main__":
    main()
