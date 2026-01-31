# config.py
import os
from dotenv import load_dotenv
from sqlalchemy.pool import StaticPool
import sqlite3

load_dotenv()

class Config:
    BASE_DIR = os.path.abspath(os.path.dirname(__file__))
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'hard to guess string'
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    API_KEY = os.environ.get('MARKETDATA_API_KEY')
    OPTIONS_URL = "https://api.marketdata.app/v1/options/chain/"
    STOCK_PRICE_URL = "https://api.marketdata.app/v1/stocks/quotes/"
    CANDLES_URL = "https://api.marketdata.app/v1/stocks/candles/"
    EARNINGS_URL = "https://api.marketdata.app/v1/stocks/earnings/"
    SQLALCHEMY_ENGINE_OPTIONS = {
        'connect_args': {
            'check_same_thread': False,
            'detect_types': sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES
        },
        'poolclass': StaticPool
    }
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL') or \
        'sqlite:///' + os.path.join(BASE_DIR, 'watchlist.db')
    EARNINGS_DB_PATH = os.path.join(BASE_DIR, 'earnings_data.db')

    # Environment variables
    PROXY_USERNAME = os.environ.get('PROXY_USERNAME')
    PROXY_PASSWORD = os.environ.get('PROXY_PASSWORD')
    NEWS_API_KEY = os.environ.get('NEWS_API_KEY')
    ANTHROPIC_API_KEY = os.environ.get('ANTHROPIC_API_KEY')
    GOOGLE_API_KEY = os.environ.get('GOOGLE_API_KEY')
    SEARCH_ENGINE_ID = os.environ.get('SEARCH_ENGINE_ID')
    REDDIT_CLIENT_ID = os.environ.get('REDDIT_CLIENT_ID')
    REDDIT_CLIENT_SECRET = os.environ.get('REDDIT_CLIENT_SECRET')
    REDDIT_USER_AGENT = os.environ.get('REDDIT_USER_AGENT')
    PUSHBULLET_API_KEY = os.environ.get('PUSHBULLET_API_KEY')
    DEEPSEEK_API_KEY = os.environ.get('DEEPSEEK_API_KEY')
    DEEPSEEK_BASE_URL = "https://api.deepseek.com"
    BASE_URL = os.environ.get('BASE_URL')
    EXTERNAL_PROGRAM_URL = os.environ.get('EXTERNAL_PROGRAM_URL') or f"{BASE_URL}:5001/receive_analysis"
    GPT4O_MINI_API_KEY = os.environ.get('GPT4O_MINI_API_KEY')
    GPT4O_MINI_BASE_URL = "https://api.openai.com/v1"  # Adjust if different

    AWS_ACCESS_KEY_ID = os.environ.get('AWS_ACCESS_KEY_ID')
    AWS_SECRET_ACCESS_KEY = os.environ.get('AWS_SECRET_ACCESS_KEY')
    AWS_REGION = os.environ.get('AWS_REGION', 'us-east-1')
    
    X_API_KEY = os.getenv('X_API_KEY')
    X_API_SECRET = os.getenv('X_API_SECRET')
    X_ACCESS_TOKEN = os.getenv('X_ACCESS_TOKEN')
    X_ACCESS_TOKEN_SECRET = os.getenv('X_ACCESS_TOKEN_SECRET')
    X_CLIENT_ID = os.getenv('X_CLIENT_ID')
    X_CLIENT_SECRET = os.getenv('X_CLIENT_SECRET')
    X_BEARER_TOKEN = os.getenv('X_BEARER_TOKEN')
    
    DRY_RUN = os.getenv('DRY_RUN', 'True').lower() == 'true'


    @staticmethod
    def init_app(app):
        pass

class DevelopmentConfig(Config):
    DEBUG = True
    SQLALCHEMY_DATABASE_URI = os.environ.get('DEV_DATABASE_URL') or \
        'sqlite:///' + os.path.join(Config.BASE_DIR, 'dev-watchlist.db')

class TestingConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = os.environ.get('TEST_DATABASE_URL') or \
        'sqlite:///' + os.path.join(Config.BASE_DIR, 'test-watchlist.db')

class ProductionConfig(Config):
    pass

config = {
    'development': DevelopmentConfig,
    'testing': TestingConfig,
    'production': ProductionConfig,
    'default': DevelopmentConfig
}
