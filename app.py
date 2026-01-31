import os
import sys
from dotenv import load_dotenv
import urllib3
from flask import Flask, jsonify
from flask_sqlalchemy import SQLAlchemy
from flask_socketio import SocketIO
from config import config
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlite3 import Connection as SQLite3Connection
from models import db
from flask_cors import CORS
from flask_migrate import Migrate
import logging
from logging.handlers import RotatingFileHandler
from utils.scheduler import init_app as init_scheduler
from utils.cache import LocalCache
from utils.common import clear_fetch_flag
from werkzeug.exceptions import HTTPException
from routes import register_routes
from services.earnings_data import init_earnings_database, check_earnings_database_age, check_earnings_data, remove_leaderboard_duplicates, clear_high_score_trades, create_analyzed_trades_table
from redis import Redis
from utils.scheduler import scheduler, init_scheduler
from werkzeug.middleware.proxy_fix import ProxyFix
from redis.exceptions import ConnectionError as RedisConnectionError
from celery_config import configure_celery
from flask.cli import with_appcontext
import click

# Set up basic logging configuration
logging.basicConfig(level=logging.DEBUG, format='%(asctime)s - %(levelname)s - %(message)s')

# Suppress warnings and set log levels for specific modules
urllib3.disable_warnings()
logging.getLogger('boto3').setLevel(logging.WARNING)
logging.getLogger('botocore').setLevel(logging.WARNING)
logging.getLogger('s3transfer').setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)
logging.getLogger('apscheduler').setLevel(logging.WARNING)
logging.getLogger("pushbullet").setLevel(logging.WARNING)
logging.getLogger("requests").setLevel(logging.WARNING)
logging.getLogger("websocket").setLevel(logging.WARNING)

# Initialize SocketIO
socketio = SocketIO()

# Load environment variables
load_dotenv()

redis_host = os.environ.get('REDIS_HOST', 'localhost')
redis_port = int(os.environ.get('REDIS_PORT', 6379))

def get_redis_client():
    try:
        client = Redis(host=redis_host, port=redis_port, db=0, socket_connect_timeout=2)
        client.ping()  # Test the connection
        return client
    except RedisConnectionError:
        logging.error(f"Failed to connect to Redis at {redis_host}:{redis_port}")
        return None

redis_client = get_redis_client()

# Custom HTTPS Connection Pool to suppress debug output
class SuppressedDebugHTTPSConnectionPool(urllib3.connectionpool.HTTPSConnectionPool):
    def _new_conn(self):
        conn = super()._new_conn()
        conn.set_debuglevel(0)
        return conn

urllib3.connectionpool.HTTPSConnectionPool = SuppressedDebugHTTPSConnectionPool

def configure_logging(app):
    if not app.debug:
        # Set up file handler
        if not os.path.exists('logs'):
            os.mkdir('logs')
        file_handler = RotatingFileHandler('logs/myapp.log', maxBytes=10240, backupCount=10)
        file_handler.setFormatter(logging.Formatter(
            '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
        ))
        file_handler.setLevel(logging.INFO)
        app.logger.addHandler(file_handler)

    # Set up console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(logging.Formatter(
        '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
    ))
    console_handler.setLevel(logging.INFO)
    app.logger.addHandler(console_handler)

    # Set the app logger level
    app.logger.setLevel(logging.INFO)

    # Configure logging for specific modules
    logging.getLogger('routes.analyzer').setLevel(logging.WARNING)

def create_app(config_name):
    app = Flask(__name__)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
    app.config.from_object(config[config_name])
    config[config_name].init_app(app)
    CORS(app, resources={r"/ai/*": {"origins": "https://spreadfinder.com"}})
    
    # Configure Celery
    configure_celery(app)

    # Set up CORS
    CORS(app)

    configure_logging(app)
    
    # Initialize database
    db.init_app(app)
    migrate = Migrate(app, db)
    
    # Set up logging
    if not app.debug:
        if not os.path.exists('logs'):
            os.mkdir('logs')
        file_handler = RotatingFileHandler('logs/myapp.log', maxBytes=10240, backupCount=10)
        file_handler.setFormatter(logging.Formatter(
            '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
        ))
        file_handler.setLevel(logging.DEBUG)
        app.logger.addHandler(file_handler)
        
        # Add StreamHandler for console output
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setLevel(logging.DEBUG)
        stream_handler.setFormatter(logging.Formatter(
            '%(asctime)s %(levelname)s: %(message)s [in %(pathname)s:%(lineno)d]'
        ))
        app.logger.addHandler(stream_handler)
    
    app.logger.setLevel(logging.DEBUG)
    app.logger.info('MyApp startup')
    
    # Initialize SocketIO with the app
    socketio.init_app(app)
    
    # Set SQLite pragma
    @event.listens_for(Engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        if isinstance(dbapi_connection, SQLite3Connection):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.close()
    
    # Register routes
    register_routes(app)
    
    # Register the covered_calls blueprint
    from routes.covered_calls import covered_calls_bp
    app.register_blueprint(covered_calls_bp, url_prefix='/covered_calls')

    from routes.analyzer import analyzer_bp
    
    # Before request handler
    @app.before_request
    def before_request():
        from routes.watchlist import update_common_data
        update_common_data()
    
    # Initialize app context
    with app.app_context():
        check_earnings_data()
        clear_fetch_flag()
        db.create_all()
        create_analyzed_trades_table()
    
    # Initialize scheduler
    init_scheduler(app)
    app.scheduler = scheduler
    
    if not scheduler.running:
        scheduler.start()
    
    # Error handler
    @app.errorhandler(Exception)
    def handle_exception(e):
        if isinstance(e, HTTPException):
            return e
        app.logger.error(f"Unhandled exception: {str(e)}", exc_info=True)
        return jsonify({"status": "error", "message": str(e)}), 500

    # Add CLI command
    @app.cli.command("clean-leaderboard")
    @with_appcontext
    def clean_leaderboard_command():
        """Remove duplicates from the leaderboard."""
        remove_leaderboard_duplicates()
        click.echo("Leaderboard cleaned successfully.")

    @app.cli.command("clear-high-scores")
    @with_appcontext
    def clear_high_scores_command():
        """Clear all high score trades."""
        clear_high_score_trades()
        click.echo("High score trades cleared successfully.")

    @app.cli.command("check-scheduler")
    @with_appcontext
    def check_scheduler_command():
        """Check the status of the scheduler and its jobs."""
        if scheduler.running:
            click.echo("Scheduler is running.")
            jobs = scheduler.get_jobs()
            click.echo(f"Total scheduled jobs: {len(jobs)}")
            for job in jobs:
                click.echo(f"Job: {job.name}, Next run: {job.next_run_time}")
        else:
            click.echo("Scheduler is not running.")

    # Health check route
    @app.route('/health')
    def health_check():
        return jsonify({"status": "OK"}), 200

    # Print registered routes for debugging
    #print(app.url_map)

    return app

# Create the app
config_name = os.getenv('FLASK_CONFIG') or 'default'
app = create_app(config_name)

def check_redis_health():
    if redis_client is None:
        app.logger.warning("Redis client is not initialized")
    else:
        try:
            redis_client.ping()
            app.logger.info("Redis connection is healthy")
        except RedisConnectionError as e:
            app.logger.error(f"Redis health check failed: {e}")

def initialize_app():
    with app.app_context():
        db.create_all()
        
        # Store the current last_updated timestamp
        from utils.cache import local_cache
        last_updated = local_cache.get('earnings_db_last_updated')
        
        # Restore the last_updated timestamp
        if last_updated:
            local_cache.set('earnings_db_last_updated', last_updated)
        
        # Check if high_score_trades table exists and create if not
        from services.earnings_data import create_high_score_trades_table
        create_high_score_trades_table()
        
        check_redis_health()

if __name__ == '__main__':
    initialize_app()
    socketio.run(app, host='0.0.0.0', port=5002, debug=True, allow_unsafe_werkzeug=True)
