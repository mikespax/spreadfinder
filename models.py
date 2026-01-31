from datetime import datetime
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

class WatchlistItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ticker = db.Column(db.String(10), nullable=False)
    side = db.Column(db.String(4), nullable=False)
    short_strike = db.Column(db.Float, nullable=False)
    long_strike = db.Column(db.Float, nullable=False)
    expiration_date = db.Column(db.String(10), nullable=False)
    ror = db.Column(db.String(10), nullable=False)
    pop = db.Column(db.String(10), nullable=False)
    ev = db.Column(db.String(10), nullable=False)
    execution = db.Column(db.String(10), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    composite_score = db.Column(db.Float(precision=2, asdecimal=True)) 
    max_pain_strike = db.Column(db.String(20))
    current_stock_price = db.Column(db.String(20))
    permanently_removed = db.Column(db.Boolean, default=False)

    __table_args__ = (
        db.UniqueConstraint('ticker', 'side', 'short_strike', 'long_strike', 'expiration_date', name='uq_watchlist_item'),
    )

    def to_dict(self):
        composite_score = self.composite_score
        if composite_score is not None:
            composite_score = round(float(composite_score), 1)
        return {
            'id': self.id,
            'ticker': self.ticker,
            'side': self.side,
            'short_strike': self.short_strike,  
            'long_strike': self.long_strike,   
            'execution': self.execution,
            'expiration_date': self.expiration_date,
            'ror': self.ror,
            'pop': self.pop,
            'ev': self.ev,
            'created_at': self.created_at.isoformat() if self.created_at else None,
            'composite_score': composite_score,
            'max_pain_strike': self.max_pain_strike,
            'current_stock_price': self.current_stock_price,
            'permanently_removed': self.permanently_removed
        }