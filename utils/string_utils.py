def price_to_float(price_str):
    if isinstance(price_str, (int, float)):
        return float(price_str)
    if isinstance(price_str, str):
        return float(price_str.replace('$', '').replace(',', '').replace('%', ''))
    raise ValueError(f"Unable to convert {price_str} to float")
    
def debug_log(message):
    # Remove API token from the message
    message = message.replace(current_app.config['API_KEY'], '[API_KEY]')
    current_app.logger.debug(message)
    socketio.emit('debug', {'message': message})