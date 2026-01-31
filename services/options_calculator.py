from flask import current_app
from scipy.stats import norm
import math
from datetime import datetime
from services.market_data import fetch_stock_price, fetch_options_chain, fetch_next_earnings
from utils.string_utils import price_to_float

def calculate_implied_volatility(option_price, stock_price, strike_price, tte, r=0.01):
    epsilon = 1.0e-5
    sigma = 0.2
    for _ in range(100):
        d1 = (math.log(stock_price / strike_price) + (r + 0.5 * sigma ** 2) * tte) / (sigma * math.sqrt(tte))
        d2 = d1 - sigma * math.sqrt(tte)
        call_price = (stock_price * norm.cdf(d1) - strike_price * math.exp(-r * tte) * norm.cdf(d2))
        vega = stock_price * norm.pdf(d1) * math.sqrt(tte)
        price_diff = option_price - call_price
        if abs(price_diff) < epsilon:
            return sigma
        sigma += price_diff / vega
    return sigma

def calculate_ror_for_column(current_price, next_price, current_strike, next_strike, stock_price, is_call=False):
    credit = current_price - next_price
    if is_call:
        max_loss = abs(current_strike - next_strike) - credit
    else:
        max_loss = abs(next_strike - current_strike) - credit

    if credit > 0 and max_loss > 0:
        ror = credit / max_loss
        ror_percentage = ror * 100
        if (is_call and current_strike < next_strike) or (not is_call and current_strike > next_strike):
            return ror_percentage
    return None

def calculate_max_pain(puts_chain, calls_chain, stock_price):
    if not puts_chain or not calls_chain:
        logging.warning(f"Incomplete options chain data for {stock_price}. Max pain calculation skipped.")
        return None

    all_strikes = sorted(set(list(map(float, puts_chain['Strike'])) + list(map(float, calls_chain['Strike']))))
    total_loss_by_strike = {}
    
    for strike in all_strikes:
        put_loss = sum(max(strike - float(put_strike), 0) * float(oi) for put_strike, oi in zip(puts_chain['Strike'], puts_chain['Open Interest']))
        call_loss = sum(max(float(call_strike) - strike, 0) * float(oi) for call_strike, oi in zip(calls_chain['Strike'], calls_chain['Open Interest']))
        total_loss_by_strike[strike] = put_loss + call_loss
    
    if total_loss_by_strike:
        max_pain_strike = min(total_loss_by_strike, key=total_loss_by_strike.get)
        return float(max_pain_strike)
    
    return None

def calculate_distance_to_max_pain(stock_price, max_pain_strike):
    if max_pain_strike is not None:
        distance = round((stock_price - max_pain_strike) * -1, 2)
        distance_pct = round(((stock_price - max_pain_strike) / stock_price) * -100, 2)
        return distance, distance_pct
    return None, None

def find_atm_option(options_chain, stock_price, option_type='put'):
    atm_option = min(zip(options_chain['Strike'], options_chain['IV']),
                     key=lambda x: abs(float(x[0]) - stock_price))
    return float(atm_option[1])  
def recalculate_trade(item, stock_price, stock_mid_price, options_chain):
    #current_app.logger.info(f"Recalculating trade for {item['ticker']}")
    #current_app.logger.info(f"Stock price: {stock_price}, Stock mid price: {stock_mid_price}")

    try:
        short_strike = price_to_float(item['short_strike'])
        long_strike = price_to_float(item['long_strike'])
        side = item['side'].lower()
        
        current_app.logger.info(f"{item['ticker']} - Side: {side}, Short strike: {short_strike}, Long strike: {long_strike}")
        
        filtered_options = [opt for opt in zip(options_chain['Strike'], options_chain['Bid'], options_chain['Ask'], options_chain['Option Side']) 
                            if opt[3].lower() == side]
        
        short_option = next((opt for opt in filtered_options if float(opt[0]) == short_strike), None)
        long_option = next((opt for opt in filtered_options if float(opt[0]) == long_strike), None)
        
        if not short_option or not long_option:
            raise ValueError("Could not find options in the chain")

        short_bid, short_ask = float(short_option[1]), float(short_option[2])
        long_bid, long_ask = float(long_option[1]), float(long_option[2])
        
        #current_app.logger.info(f"{item['ticker']} - Side: {side}, Short strike: {short_strike}, Long strike: {long_strike}")

        #current_app.logger.info(f"Short option - Strike: {short_strike}, Bid: {short_bid}, Ask: {short_ask}")
        #current_app.logger.info(f"Long option - Strike: {long_strike}, Bid: {long_bid}, Ask: {long_ask}")

        credit_bid = short_bid - long_ask
        credit_ask = short_ask - long_bid
        credit_mid = (credit_bid + credit_ask) / 2

        #current_app.logger.info(f"Credit - Bid: {credit_bid}, Ask: {credit_ask}, Mid: {credit_mid}")

        min_credit = price_to_float(item['execution'])
        
        if credit_bid > 0:
            min_credit = min(min_credit, credit_bid)

        #current_app.logger.info(f"Min credit: {min_credit}")

        max_loss = abs(short_strike - long_strike) - credit_bid

        #current_app.logger.info(f"Max loss: {max_loss}")

        ror_bid = (credit_bid / max_loss) * 100 if max_loss != 0 else float('inf')
        ror_mid = (credit_mid / max_loss) * 100 if max_loss != 0 else float('inf')
        ror_ask = (credit_ask / max_loss) * 100 if max_loss != 0 else float('inf')

        #current_app.logger.info(f"ROR - Bid: {ror_bid}, Mid: {ror_mid}")

        max_pain_strike = calculate_max_pain(options_chain, options_chain, stock_price)
        
        distance_to_pain, distance_to_pain_pct = calculate_distance_to_max_pain(stock_price, max_pain_strike) 

        if max_pain_strike is not None:
            dist_to_max_pain = (stock_price - max_pain_strike) / max_pain_strike * 100
            dist_of_short_strike_to_max_pain = (short_strike - max_pain_strike) / max_pain_strike * 100
            
            if side == 'call':
                risk_factor = dist_to_max_pain - dist_of_short_strike_to_max_pain
            elif side == 'put':
                risk_factor = dist_of_short_strike_to_max_pain - dist_to_max_pain
            else:
                risk_factor = 0

            composite_score = round(-risk_factor, 1) 
        else:
            composite_score = None

        tte = max((datetime.strptime(item['expiration_date'], '%Y-%m-%d') - datetime.now()).days, 1) / 252

        atm_iv = find_atm_option(options_chain, stock_price, option_type='put')
        
        if side == 'call':
            an = (short_strike - stock_price) / stock_price
            pop = norm.cdf(an / (atm_iv * math.sqrt(tte)))
        else:  # Put
            ao = (stock_price - short_strike) / stock_price
            pop = norm.cdf(ao / (atm_iv * math.sqrt(tte)))

        ev_bid = (pop * credit_bid) - ((1 - pop) * max_loss)
        ev_mid = (pop * credit_mid) - ((1 - pop) * max_loss)
        ev_ask = (pop * credit_ask) - ((1 - pop) * max_loss)
        # Fetch days until next earnings report
        next_er_date, next_er_time, days_until_er = fetch_next_earnings(item['ticker'])

        updated_item = {
            'id': item.get('id', ''),
            'ticker': item['ticker'],
            'side': item['side'],
            'current_stock_price': f"${stock_price:.2f}",
            'short_strike': f"${short_strike:.1f}",
            'long_strike': f"${long_strike:.1f}",
            'ror': f"{round(ror_bid)}%",
            'ror2': f"{round(ror_mid)}%",
            'ror3': f"{round(ror_ask)}%",
            'pop': f"{round(pop*100)}%",
            'ev': f"-${abs(ev_bid):.2f}" if ev_bid < 0 else f"${ev_bid:.2f}",
            'ev2': f"-${abs(ev_mid):.2f}" if ev_mid < 0 else f"${ev_mid:.2f}",
            'ev3': f"-${abs(ev_ask):.2f}" if ev_ask < 0 else f"${ev_ask:.2f}",
            'execution': item['execution'],
            'current_mid': f"${credit_mid:.2f}", 
            'days_until_er': days_until_er if days_until_er is not None else 'N/A',
            'expiration_date': item['expiration_date'],
            'implied_volatility': f"{round(atm_iv*100)}%",
            'min_credit': f"${min_credit:.2f}",
            'max_credit': f"${credit_ask:.2f}",
            'composite_score': composite_score,
            'max_pain_strike': f"${max_pain_strike:.1f}" if max_pain_strike is not None else "N/A"
        }
        #current_app.logger.info(f"Updated item: {updated_item}")
        return updated_item
    except Exception as e:
        current_app.logger.error(f"Error recalculating trade for {item['ticker']}: {e}")
        return item