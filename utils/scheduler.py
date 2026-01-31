from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.schedulers import SchedulerNotRunningError
from utils.cache import local_cache
import threading
import sqlite3
from services.earnings_data import DB_NAME, check_expired_trades, update_future_earnings
from datetime import datetime, timedelta
from flask import current_app
from pytz import timezone
from config import Config
from services.safety_score import update_sp500_safety_metrics, create_company_safety_scores_table
from services.er_data_collector import update_er_data, sync_with_existing_er_data
from services.market_data import fetch_next_earnings
from flask import current_app

import logging

DB_NAME = Config.EARNINGS_DB_PATH


scheduler = BackgroundScheduler()
scheduler_lock = threading.Lock()

def run_job_with_app_context(app, job_func):
    with app.app_context():
        job_func()


def start_scheduler():
    with scheduler_lock:
        if not scheduler.running:
            scheduler.start()

def update_er_data_wrapper():
    with current_app.app_context():
        try:
            update_er_data()
            sync_with_existing_er_data()
            logging.info("Successfully updated historical ER data")
        except Exception as e:
            logging.error(f"Error updating historical ER data: {e}", exc_info=True)

def shutdown_scheduler():
    with scheduler_lock:
        try:
            if scheduler.running:
                scheduler.shutdown()
        except (SchedulerNotRunningError, AttributeError):
            # Scheduler wasn't running or has already been shut down
            pass

def update_earnings_wrapper():
    try:
        update_future_earnings()
    except Exception as e:
        logging.error(f"Error updating earnings: {e}")


def update_sp500_metrics_wrapper():
    with current_app.app_context():
        try:
            start_time = datetime.now()
            logging.info(f"Starting S&P 500 safety metrics and company scores update at {start_time}")

            update_sp500_safety_metrics()

            end_time = datetime.now()
            duration = end_time - start_time
            logging.info(f"Successfully updated S&P 500 safety metrics and company scores")
            logging.info(f"Update completed at {end_time}. Duration: {duration}")

            # Verify the update by checking the latest entry
            conn = sqlite3.connect(DB_NAME)
            c = conn.cursor()
            
            c.execute("SELECT update_date FROM sp500_safety_metrics ORDER BY update_date DESC LIMIT 1")
            latest_update = c.fetchone()
            
            c.execute("SELECT COUNT(*) FROM company_safety_scores")
            company_count = c.fetchone()[0]

            conn.close()

            if latest_update:
                logging.info(f"Latest S&P 500 metrics update date: {latest_update[0]}")
            else:
                logging.warning("No S&P 500 metrics found in the database after update")

            logging.info(f"Number of companies with safety scores: {company_count}")

        except Exception as e:
            logging.error(f"Error updating S&P 500 safety metrics and company scores: {e}", exc_info=True)


def clean_leaderboard():
    logging.info("Starting leaderboard cleaning process...")
    with current_app.app_context():
        try:
            conn = sqlite3.connect(DB_NAME)
            c = conn.cursor()
            
            now = datetime.now().date()
            
            # Log the current state before cleaning
            c.execute("SELECT COUNT(*) FROM high_score_trades WHERE date(expiration_date) <= ?", (now.isoformat(),))
            expired_count = c.fetchone()[0]
            logging.info(f"Found {expired_count} expired trades before cleaning")

            # Remove expired trades
            c.execute("""
                DELETE FROM high_score_trades 
                WHERE date(expiration_date) <= ?
            """, (now.isoformat(),))
            
            removed_count = c.rowcount
            conn.commit()
            conn.close()
            
            logging.info(f"Cleaned leaderboard: removed {removed_count} expired trades")
        except Exception as e:
            logging.error(f"Error cleaning leaderboard: {e}", exc_info=True)
    logging.info("Leaderboard cleaning process completed.")

def init_scheduler(app):
    scheduler.add_job(func=lambda: run_job_with_app_context(app, local_cache.clear_old_entries), trigger="interval", hours=72)
    
    # Add the new daily task to update past earnings
    scheduler.add_job(func=update_earnings_wrapper, trigger="cron", hour=1, minute=0)  # Run every day at 1:00 AM
    
    est = timezone('US/Eastern')
    
    # Clear old cache entries every 72 hours
    scheduler.add_job(
        func=local_cache.clear_old_entries,
        trigger="interval",
        hours=72,
        name="Clear old cache entries"
    )
    
    # Update future earnings dates twice a week
    scheduler.add_job(
        func=lambda: run_job_with_app_context(app, update_future_earnings),
        trigger="cron",
        day_of_week='mon,thu',
        hour=2,
        minute=0,
        timezone=est,
        name="Update future earnings"
    )
    
    # Update past earnings daily
    scheduler.add_job(
        func=lambda: run_job_with_app_context(app, update_earnings_wrapper),
        trigger="cron",
        hour=1,
        minute=0,
        timezone=est,
        name="Update earnings"
    )
    
    # Check expired trades every Friday
    scheduler.add_job(
        func=lambda: run_job_with_app_context(app, check_expired_trades),
        trigger="cron",
        day_of_week='fri',
        hour=16,
        minute=0,
        timezone=est,
        name="Check expired trades"
    )
    
    # Update the clean_leaderboard job
    try:
        clean_leaderboard_job = scheduler.add_job(
            func=lambda: run_job_with_app_context(app, clean_leaderboard),
            trigger="cron",
            day_of_week='fri',
            hour=16,
            minute=5,
            timezone=est,
            name="Clean leaderboard",
            id="clean_leaderboard"
        )
        
        if clean_leaderboard_job:
            logging.info(f"Leaderboard cleaning job scheduled successfully")
            # Get the next run time from the scheduler
            next_run = scheduler.get_job('clean_leaderboard').next_run_time
            logging.info(f"Next scheduled run for leaderboard cleaning: {next_run}")
        else:
            logging.warning("Failed to schedule leaderboard cleaning job (job is None)")
    except Exception as e:
        logging.error(f"Error scheduling leaderboard cleaning job: {str(e)}")


    # Update S&P 500 metrics weekly
    scheduler.add_job(
        func=lambda: run_job_with_app_context(app, update_sp500_metrics_wrapper),
        trigger="cron",
        day_of_week='mon',
        hour=2,
        minute=30,
        timezone=est,
        name="Update S&P 500 metrics"
    )

    # Update historical ER data daily
    scheduler.add_job(
        func=lambda: run_job_with_app_context(app, update_er_data_wrapper),
        trigger="cron",
        hour=3,
        minute=0,
        timezone=est,
        name="Update historical ER data"
    )

    # Create company safety scores table if it doesn't exist
    with app.app_context():
        create_company_safety_scores_table()

    @app.before_request
    def start_scheduler_before_request():
        start_scheduler()
    
    app.scheduler = scheduler
    
    # Ensure the scheduler is shut down when the app is closing
    app.teardown_appcontext(lambda exception: shutdown_scheduler())

def init_app(app):
    init_scheduler(app)