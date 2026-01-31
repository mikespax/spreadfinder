from celery_config import celery
from sync_to_sheets import process_analysis_result
import logging
import sqlite3

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@celery.task(name='sf.process_result') 
def process_analysis_result_task(analysis_data):
    try:
        process_analysis_result(analysis_data)
    except Exception as e:
        logging.error(f"Error in background task: {e}", exc_info=True)

@celery.task(name='sf.add_high_score') 
def add_high_score_trade_task(trade_data):
    try:
        logger.info(f"Adding high score trade: {trade_data}")
        from services.earnings_data import add_or_update_high_score_trade
        add_or_update_high_score_trade(trade_data)
        logger.info(f"Successfully added high score trade for {trade_data.get('ticker', 'UNKNOWN')}")
    except Exception as e:
        logger.error(f"Error in add_high_score_trade_task: {str(e)}", exc_info=True)
        logger.error(f"Trade data causing error: {trade_data}")
