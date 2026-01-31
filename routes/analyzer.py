from flask import Blueprint, render_template, request, Response, send_file, jsonify, send_from_directory, current_app
import subprocess
import os
import logging
import threading
import queue
import time
from datetime import datetime, timedelta
import pytz
import re
import uuid
from config import Config
from services.earnings_data import get_tickers_with_upcoming_earnings_for_period

analyzer_bp = Blueprint('analyzer', __name__)
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO) 

job_statuses = {}

DB_NAME = Config.EARNINGS_DB_PATH
PROJECT_ROOT = '/options'

def run_analysis(job_id, command):
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1, universal_newlines=True)
    
    q = queue.Queue()
    def enqueue_output(out, queue):
        for line in iter(out.readline, b''):
            queue.put(line)
        out.close()

    t = threading.Thread(target=enqueue_output, args=(process.stdout, q))
    t.daemon = True
    t.start()

    file_url = None
    timeout = 6000  # 10 minutes timeout
    start_time = time.time()

    while True:
        try:
            line = q.get_nowait()
        except queue.Empty:
            if process.poll() is not None:
                break
            if time.time() - start_time > timeout:
                process.kill()
                job_statuses[job_id] = {"status": "failed", "error": "Process took too long to complete"}
                return
            time.sleep(0.1)
        else:
            logger.debug(line.strip())  # Change to debug level
            if line.startswith("Access the results at:"):
                file_url = line.split(": ")[1].strip()
                logger.info(f"File URL found: {file_url}")  # Log important info at INFO level

    if file_url:
        job_statuses[job_id] = {"status": "completed", "file_url": file_url}
    else:
        job_statuses[job_id] = {"status": "failed", "error": "Failed to generate results URL"}

@analyzer_bp.route('/check_status/<job_id>', methods=['GET'])
def check_status(job_id):
    status = job_statuses.get(job_id, {"status": "not_found"})
    return jsonify(status)

@analyzer_bp.route('/', methods=['GET', 'POST'])
def analyzer():
    if request.method == 'POST':
        try:
            job_id = str(uuid.uuid4())
            command = ['python', 'manage_earnings_db.py', 'research_and_analyze']
            
            # Check for command line override
            if 'command_override' in request.form and request.form['command_override'].strip():
                # Parse the command line override
                import shlex
                override_args = shlex.split(request.form['command_override'])
                command.extend(override_args)
            else:
                # Process normal form inputs
                for key, value in request.form.items():
                    if key in ['ai', 'er', 'trending', 'leaderboard', 'exclude', 'all', 'all_columns']:
                        if value == 'true':
                            command.append(f'--{key}')
                    elif key == 'manual_tickers':
                        tickers = [ticker.strip().upper() for ticker in re.split(r'[,\s]+', value) if ticker.strip()]
                        if tickers:
                            command.extend(['--manual_tickers'] + tickers)
                    elif key == 'side':
                        command.extend(['--side', value])
                    elif value:
                        command.extend([f'--{key}', value])

            logger.info(f"Starting analysis job {job_id}")
            logger.debug(f"Executing command: {' '.join(command)}")

            threading.Thread(target=run_analysis, args=(job_id, command)).start()
            job_statuses[job_id] = {"status": "running"}
            
            return jsonify({"job_id": job_id})

        except Exception as e:
            logger.error(f"An error occurred: {str(e)}", exc_info=True)
            return jsonify({"error": str(e)}), 500
    
    return render_template('analyzer.html')

@analyzer_bp.route('/download/<filename>')
def download_file(filename):
    results_folder = os.path.join(PROJECT_ROOT, 'results')
    return send_file(os.path.join(results_folder, filename), as_attachment=True)

@analyzer_bp.route('/results/<path:filename>')
def serve_results(filename):
    results_folder = os.path.join(PROJECT_ROOT, 'results')
    return send_from_directory(results_folder, filename)

@analyzer_bp.route('/get_upcoming_earnings/<period>', methods=['GET'])
def get_upcoming_earnings(period):
    try:
        est = pytz.timezone('US/Eastern')
        now = datetime.now(est)
        today = now.date()
        current_weekday = today.weekday()

        if period == 'this_week':
            start_date = today
            days_until_friday = (4 - current_weekday) % 7
            end_date = today + timedelta(days=days_until_friday)
        elif period == 'next_week':
            days_until_friday = (4 - current_weekday) % 7
            this_friday = today + timedelta(days=days_until_friday)
            start_date = this_friday + timedelta(days=3)  # Next Monday
            end_date = start_date + timedelta(days=4)  # Next Friday
        else:
            return jsonify({"error": "Invalid period specified"}), 400

        logging.info(f"Period: {period}")
        logging.info(f"Current date and time (EST): {now}")
        logging.info(f"Start date: {start_date}")
        logging.info(f"End date: {end_date}")

        earnings_data = get_tickers_with_upcoming_earnings_for_period(start_date, end_date)
        
        # Extract only the tickers from the earnings data
        tickers = [ticker for ticker, _, _ in earnings_data]

        logging.info(f"Returning {len(tickers)} tickers with upcoming earnings for {period}")
        logging.info(f"First 5 tickers: {tickers[:5]}")

        return jsonify(tickers)

    except Exception as e:
        logging.error(f"Error in get_upcoming_earnings route: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500
