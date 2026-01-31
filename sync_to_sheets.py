import csv
import time
import os
import logging
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from pushbullet import Pushbullet
from pushbullet.errors import PushbulletError
from googleapiclient.errors import HttpError
from config import Config
import json
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from services.earnings_data import get_top_trades
import re
import sqlite3

DB_NAME = Config.EARNINGS_DB_PATH

def write_data_to_shared_file(data):
    shared_folder = '/blm/tophat/app'
    os.makedirs(shared_folder, exist_ok=True)
    file_path = os.path.join(shared_folder, 'latest_trade_data.json')
    
    with open(file_path, 'w') as f:
        json.dump(data, f)
    
    logging.info(f"Trade data written to shared file: {file_path}")

def format_percentage(value):
    try:
        return f"{int(float(value))}%"
    except (ValueError, TypeError):
        return "0%"

# Define the header for the Analysis sheet
ANALYSIS_SHEET_HEADER = [
    'Date of Analysis', 'Ticker', 'Side', 'Short Strike', 'Long Strike', 'Current Stock Price',
    'Expiration Date', 'Analysis Score', 'Composite Score', 'Days to ER', 'Implied Volatility',
    'Next Earnings Date', 'ROR', 'EV', 'POP', 'Max Pain Strike', 'Analysis Source', 'Analysis Text', 'Chart URL',
    'RSI', 'Supertrend', 'Full Prompt' 
]

# Set up logging
logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')
logging.getLogger("pushbullet").setLevel(logging.WARNING)

# Set up credentials
creds = Credentials.from_service_account_file('google.json', scopes=['https://www.googleapis.com/auth/spreadsheets'])

# Create Google Sheets API client
service = build('sheets', 'v4', credentials=creds)

# ID of your Google Sheet
SPREADSHEET_ID = '1k46UQ-FU4s7viQdZs0Hr5kzyUm6d_fvKIbTs6AfFrXY'

def read_csv(filename):
    with open(filename, 'r') as file:
        reader = csv.reader(file)
        return list(reader)

def clear_sheet():
    service.spreadsheets().values().clear(
        spreadsheetId=SPREADSHEET_ID,
        range='Scanner!A1:Z',
        body={}
    ).execute()
    logging.info("Cleared existing data from the sheet")

def update_sheet(data):
    body = {
        'values': data
    }
    service.spreadsheets().values().update(
        spreadsheetId=SPREADSHEET_ID,
        range='Scanner!A1',
        valueInputOption='USER_ENTERED',
        body=body
    ).execute()
    logging.info("Updated sheet with new data")

def create_logs_sheet_if_not_exists():
    try:
        sheet_metadata = service.spreadsheets().get(spreadsheetId=SPREADSHEET_ID).execute()
        sheets = sheet_metadata.get('sheets', '')
        if not any(sheet['properties']['title'] == 'Logs' for sheet in sheets):
            requests = [{
                'addSheet': {
                    'properties': {
                        'title': 'Logs'
                    }
                }
            }]
            body = {'requests': requests}
            service.spreadsheets().batchUpdate(spreadsheetId=SPREADSHEET_ID, body=body).execute()
            logging.info("Created 'Logs' sheet")
    except Exception as e:
        logging.error(f"Error creating 'Logs' sheet: {e}")

def sync_incomplete_data_log():
    try:
        with open('incomplete_data_log.csv', 'r') as file:
            csv_content = file.read().splitlines()

        # Reorganize the CSV content
        header = csv_content[0].split(',')
        data_rows = [row.split(',') for row in csv_content[1:]]

        # Move 'Incomplete Tickers' to the last column
        incomplete_tickers_index = header.index('Incomplete Tickers')
        header.append(header.pop(incomplete_tickers_index))
        for row in data_rows:
            row.append(row.pop(incomplete_tickers_index))

        # Reverse the order of rows to have newest entries at the top
        data_rows.reverse()
        
        values = [header] + data_rows

        body = {
            'values': values
        }

        service.spreadsheets().values().clear(
            spreadsheetId=SPREADSHEET_ID,
            range='Logs!A1:Z',
            body={}
        ).execute()

        service.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range='Logs!A1',
            valueInputOption='USER_ENTERED',
            body=body
        ).execute()

        logging.info("Synced incomplete_data_log to Google Sheets")
    except Exception as e:
        logging.error(f"Error syncing incomplete_data_log: {e}")

def main():
    watchlist_file = 'watchlist.csv'
    log_file = 'incomplete_data_log.csv'
    last_watchlist_modified = 0
    last_log_modified = 0
    last_high_score_update = 0 
    last_watchlist_data = []

    create_logs_sheet_if_not_exists()
    create_high_score_trades_sheet_if_not_exists()
   
    while True:
        try:
            current_watchlist_modified = os.path.getmtime(watchlist_file)
            current_log_modified = os.path.getmtime(log_file)

            if current_watchlist_modified > last_watchlist_modified:
                logging.info("Watchlist CSV file modified, processing updates")
                watchlist_data = read_csv(watchlist_file)
                
                # Check for new trades
                new_trades = [trade for trade in watchlist_data if trade not in last_watchlist_data]
                new_trades_count = len(new_trades)
                
                if new_trades:
                    clear_sheet()
                    update_sheet(watchlist_data)
                
                last_watchlist_modified = current_watchlist_modified
                last_watchlist_data = watchlist_data

            if current_log_modified > last_log_modified:
                logging.info("Log CSV file modified, updating log sheet")
                sync_incomplete_data_log()
                last_log_modified = current_log_modified

            # Update High Score Trades sheet every 5 minutes
            if time.time() - last_high_score_update > 300:  # 300 seconds = 5 minutes
                top_trades = get_top_trades()
                update_high_score_trades_sheet(top_trades)
                last_high_score_update = time.time()
        

        except Exception as e:
            logging.error(f"Error in main loop: {e}", exc_info=True)

        time.sleep(30)  # Check every 30 seconds

if __name__ == '__main__':
    logging.info("Script started")
    try:
        main()
    except Exception as e:
        logging.critical(f"Critical error in main function: {e}", exc_info=True)

def create_analysis_sheet_if_not_exists():
    try:
        sheet_metadata = service.spreadsheets().get(spreadsheetId=SPREADSHEET_ID).execute()
        sheets = sheet_metadata.get('sheets', '')
        if not any(sheet['properties']['title'] == 'Analysis' for sheet in sheets):
            requests = [{
                'addSheet': {
                    'properties': {
                        'title': 'Analysis'
                    }
                }
            }]
            body = {'requests': requests}
            service.spreadsheets().batchUpdate(spreadsheetId=SPREADSHEET_ID, body=body).execute()
            logging.info("Created 'Analysis' sheet")

        # Always set up headers, even if the sheet already exists
        headers = ANALYSIS_SHEET_HEADER
        result = service.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range='Analysis!A1',
            valueInputOption='RAW',
            body={'values': [headers]}
        ).execute()
        logging.info(f"Set up headers in 'Analysis' sheet: {result}")
    except Exception as e:
        logging.error(f"Error creating or setting up 'Analysis' sheet: {e}")



# Make sure to export this function
__all__ = ['update_analysis_sheet', 'send_analysis_notification', 'create_analysis_sheet_if_not_exists']

@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=4, max=10),
    retry=retry_if_exception_type(HttpError)
)

def update_analysis_sheet(analysis_data):
    try:
        # Define the header
        header = ANALYSIS_SHEET_HEADER
        
        # Fetch existing data
        result = service.spreadsheets().values().get(
            spreadsheetId=SPREADSHEET_ID,
            range='Analysis!A:W'
        ).execute()
        existing_values = result.get('values', [])
        logging.info(f"Fetched existing values: {existing_values[:1]}")
        
        # Always update the header row
        service.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range='Analysis!A1',
            valueInputOption='RAW',
            body={'values': [header]}
        ).execute()
        logging.info("Updated header row")

        # Write data to shared file before updating the sheet
        for data in analysis_data:
            write_data_to_shared_file(data)
        
        # Prepare new data
        new_values = []
        for data in analysis_data:
            row = []
            for key in header:
                value = data.get(key, '')
                if key == 'Analysis Source':
                    logging.info(f"Processing Analysis Source: {value}")
                    if re.match(r'\d+\.\d+\.\d+\.\d+', value):
                        value = f"{value}"
                    elif not value.startswith("IP:"):
                        value = f"IP: {data.get('user_ip', 'Unknown')}"
                    value = str(value)[:1000]
                    logging.info(f"Processed Analysis Source: {value}")
                elif key == 'Analysis Text':
                    match = re.search(r'analysis:\s*(.*)', str(value), re.DOTALL)
                    if match:
                        value = match.group(1).strip()
                    value = value.replace('{', '').replace('}', '').replace('"', '')
                    value = '\n'.join([line for line in value.split('\n') if not line.strip().startswith(('1.', '2.', '3.', '4.', '5.', '6.'))])
                    value = value.strip()
                elif key == 'Side':
                    value = value.lower()
                    if 'call' in value or value == 'c':
                        value = 'C'
                    elif 'put' in value or value == 'p':
                        value = 'P'
                    else:
                        value = 'Unknown'
                elif key == 'Composite Score' and value != 'N/A':
                    value = f"{int(float(value))}"
                elif key in ['ROR', 'POP', 'Implied Volatility']:
                    if value and not isinstance(value, str):
                        value = f"{value:.2f}"
                    elif isinstance(value, str):
                        value = value.strip('%').strip('$')
                elif key in ['EV', 'Max Pain Strike', 'Current Stock Price', 'Short Strike', 'Long Strike']:
                    if value and not isinstance(value, str):
                        value = f"{value:.2f}"
                    elif isinstance(value, str):
                        value = value.strip('$')
                elif key in ['Days to ER', 'Next Earnings Date', 'RSI', 'Supertrend']:
                    value = str(value).strip('$')
                elif key == 'Full Prompt':
                    value = value[:50000] if value else ''
                elif key == 'Chart URL':
                    logging.info(f"Processing Chart URL: {value}")
                    value = str(value) if value else 'N/A'
                row.append(value)
            new_values.append(row)

        # Log the chart URL for each row
        for row in new_values:
            chart_url_index = header.index('Chart URL')
            logging.info(f"Chart URL in row: {row[chart_url_index]}")
        
        # Split the update into smaller chunks
        chunk_size = 10  # Adjust this value as needed
        for i in range(0, len(new_values), chunk_size):
            chunk = new_values[i:i+chunk_size]
            
            logging.info(f"Updating chunk {i//chunk_size + 1} of {len(new_values)//chunk_size + 1}")
            
            insert_result = service.spreadsheets().values().update(
                spreadsheetId=SPREADSHEET_ID,
                range=f'Analysis!A{2 + i}',
                valueInputOption='RAW',
                body={'values': chunk},
                includeValuesInResponse=True
            ).execute()
            
            logging.info(f"Inserted chunk of {len(chunk)} entries")

        logging.info(f"Completed inserting all {len(new_values)} new entries")
        
    except HttpError as e:
        logging.error(f"HTTP error updating Analysis sheet: {e}")
        raise  # Re-raise the exception to trigger a retry
    except Exception as e:
        logging.error(f"Error updating Analysis sheet: {e}")
        logging.error(f"Error details: {str(e)}")
        raise  # Re-raise the exception to prevent further processing if there's a critical error


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=4, max=10))
def send_analysis_notification(analysis_result):
    try:
        logging.info(f"Received analysis_result: {analysis_result}")
        pb = Pushbullet(Config.PUSHBULLET_API_KEY)
        
        ticker = analysis_result['Ticker']
        side_input = analysis_result['Side'].lower()  # Convert to lowercase for case-insensitive comparison

        # Determine option type
        if 'call' in side_input:
            option_type = 'call'
            side_abbr = 'C'
        elif 'put' in side_input:
            option_type = 'put'
            side_abbr = 'P'
        else:
            option_type = 'unknown'
            side_abbr = 'U' 
        is_bullish = 'bullish' in side_input
        short_strike = analysis_result['Short Strike']
        long_strike = analysis_result['Long Strike']
        stock_price = analysis_result['Current Stock Price']
        score = analysis_result['Analysis Score']
        
        title = f"{ticker}/{side_abbr}/{stock_price}/{short_strike}/{long_strike}"
        message = f"/{score}🤖"
        
        pb.push_note(title, message)
        logging.info(f"Sent Pushbullet notification for analysis of {ticker}")
    except KeyError as e:
        logging.error(f"KeyError in send_analysis_notification: {e}")
        logging.error(f"Available keys: {analysis_result.keys()}")
    except Exception as e:
        logging.error(f"Error sending Pushbullet notification: {e}")
        raise  # Re-raise the exception to trigger a retry

def process_analysis_result(analysis_data):
    try:
        if 'data' in analysis_data and isinstance(analysis_data['data'], dict):
            item = analysis_data['data']
            analysis_item = item.get('analysis_data', item)
            
            # Remove unwanted prompt from Full Prompt
            if 'Full Prompt' in analysis_item:
                prompt_start = "Based on the comprehensive information provided, conduct a detailed analysis of the trade"
                prompt_end = "IMPORTANT: Avoid special characters, formatting, or line breaks within the JSON structure. The analysis should be a single line of text without newline characters."
                full_prompt = analysis_item['Full Prompt']
                if prompt_start in full_prompt and prompt_end in full_prompt:
                    start_idx = full_prompt.find(prompt_start)
                    end_idx = full_prompt.find(prompt_end) + len(prompt_end)
                    analysis_item['Full Prompt'] = full_prompt[:start_idx] + full_prompt[end_idx:]

            # Update the Analysis sheet
            #update_analysis_sheet([analysis_item])
            store_analyzed_trade(analysis_item)
            
            # Send Pushbullet notification
            send_analysis_notification(analysis_item)
            
            # Check if Chart URL exists before logging and updating
            if 'Chart URL' in analysis_item:
                logging.info(f"Chart URL before updating Google Sheets: {analysis_item['Chart URL']}")
                #update_chart_url(analysis_item['Ticker'], analysis_item['Chart URL'])
            #else:
                #logging.info(f"No Chart URL available for {analysis_item.get('Ticker', 'Unknown Ticker')}")
            
            # Add high-scoring trade
            trade_data = {
                'ticker': analysis_item.get('Ticker', 'Unknown'),
                'expiration_date': analysis_item.get('Expiration Date', 'Unknown'),
                'side': analysis_item.get('Side', 'Unknown'),
                'short_strike': float(analysis_item.get('Short Strike', '0').replace('$', '')),
                'long_strike': float(analysis_item.get('Long Strike', '0').replace('$', '')),
                'score': float(analysis_item.get('Analysis Score', '0')),
                'pop': format_percentage(analysis_item.get('POP', '0').rstrip('%')),
                'ev': float(analysis_item.get('EV', '0').replace('$', ''))
            }
            
            from celery_app import add_high_score_trade_task
            add_high_score_trade_task.delay(trade_data)
            
            logging.info(f"Successfully processed analysis result for {trade_data['ticker']}")
        else:
            logging.error("Invalid analysis data format. Expected 'data' key with a dictionary.")
            logging.error(f"Received data: {analysis_data}")
    except KeyError as e:
        logging.error(f"KeyError in process_analysis_result: {e}")
        logging.error(f"Available keys: {analysis_data.keys()}")
    except Exception as e:
        logging.error(f"Error processing analysis result: {e}")
        logging.error(f"Full analysis data: {analysis_data}")

def update_chart_url(ticker, chart_url):
    try:
        result = service.spreadsheets().values().get(
            spreadsheetId=SPREADSHEET_ID,
            range='Analysis!A:W'  # Updated to include all columns
        ).execute()
        values = result.get('values', [])
        logging.debug(f"Fetched values from sheet: {values[:1]}")  # Log the header row

        expected_header = ANALYSIS_SHEET_HEADER
        
        if len(values) > 0 and values[0] == expected_header:
            for i, row in enumerate(values[1:], start=2):
                if row[1] == ticker:
                    service.spreadsheets().values().update(
                        spreadsheetId=SPREADSHEET_ID,
                        range=f'Analysis!S{i}',
                        valueInputOption='USER_ENTERED',
                        body={'values': [[chart_url]]}
                    ).execute()
                    logging.info(f"Updated Chart URL for {ticker}: {chart_url}")
                    break
            else:
                logging.warning(f"No matching row found for ticker {ticker}")
        else:
            logging.warning("Analysis sheet is empty or header row is incorrect")
            logging.debug(f"Expected header: {expected_header}")
            logging.debug(f"Actual header: {values[0] if values else 'No values'}")
    except Exception as e:
        logging.error(f"Error updating Chart URL: {e}")

def create_high_score_trades_sheet_if_not_exists():
    try:
        sheet_metadata = service.spreadsheets().get(spreadsheetId=SPREADSHEET_ID).execute()
        sheets = sheet_metadata.get('sheets', '')
        if not any(sheet['properties']['title'] == 'High Score Trades' for sheet in sheets):
            requests = [{
                'addSheet': {
                    'properties': {
                        'title': 'High Score Trades'
                    }
                }
            }]
            body = {'requests': requests}
            service.spreadsheets().batchUpdate(spreadsheetId=SPREADSHEET_ID, body=body).execute()
            logging.info("Created 'High Score Trades' sheet")

        # Set up headers
        headers = ['Ticker', 'Expiration Date', 'Side', 'Short Strike', 'Long Strike', 'Score', 'EV', 'Created At']
        result = service.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range='High Score Trades!A1',
            valueInputOption='RAW',
            body={'values': [headers]}
        ).execute()
        logging.info(f"Set up headers in 'High Score Trades' sheet: {result}")
    except Exception as e:
        logging.error(f"Error creating or setting up 'High Score Trades' sheet: {e}")

def update_high_score_trades_sheet(trades):
    try:
        values = [[
            trade['ticker'],
            datetime.strptime(trade['expiration_date'], '%m/%d/%Y').strftime('%m/%d/%y'),
            trade['side'],
            trade['short_strike'],
            trade['long_strike'],
            trade['score'],
            trade['ev'],
            trade['created_at']
        ] for trade in trades]

        result = service.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range='High Score Trades!A2',
            valueInputOption='RAW',
            body={'values': values}
        ).execute()
        logging.info(f"Updated High Score Trades sheet: {result}")
    except Exception as e:
        logging.error(f"Error updating High Score Trades sheet: {e}")

def store_analyzed_trade(trade_data):
    conn = sqlite3.connect(DB_NAME)
    c = conn.cursor()
    c.execute('''INSERT INTO analyzed_trades 
                 (ticker, side, short_strike, long_strike, expiration_date, analysis_date, recommendation)
                 VALUES (?, ?, ?, ?, ?, ?, ?)''',
              (trade_data['Ticker'], trade_data['Side'], trade_data['Short Strike'],
               trade_data['Long Strike'], trade_data['Expiration Date'],
               trade_data['Date of Analysis'], trade_data.get('emoji_recommendation', 'N/A')))
    conn.commit()
    conn.close()

