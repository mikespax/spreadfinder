from .home import home_bp
from .research import research_bp
from .watchlist import watchlist_bp
from .ai_routes import ai_bp
from .covered_calls import covered_calls_bp
from .analyzer import analyzer_bp

def register_routes(app):
    app.register_blueprint(home_bp)
    app.register_blueprint(research_bp)
    app.register_blueprint(ai_bp, url_prefix='/ai')
    app.register_blueprint(watchlist_bp, url_prefix='/')
    app.register_blueprint(analyzer_bp, url_prefix='/analyzer')