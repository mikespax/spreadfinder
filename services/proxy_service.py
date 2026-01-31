import requests
import logging
import random
import time
import os
from config import Config
from requests.exceptions import RequestException, Timeout, SSLError


PROXY_USERNAME = os.environ.get('PROXY_USERNAME')
PROXY_PASSWORD = os.environ.get('PROXY_PASSWORD')

if not PROXY_USERNAME or not PROXY_PASSWORD:
    raise ValueError("Proxy username or password not set in environment variables")

proxy = f"http://{PROXY_USERNAME}:{PROXY_PASSWORD}@us.smartproxy.com:10000"

proxies = {
    "http": proxy,
    "https": proxy,
}

def test_proxy_connection():
    try:
        response = requests.get('https://api.ipify.org?format=json', proxies={'https': proxy}, timeout=10)
        print(f"Proxy IP: {response.json()['ip']}")
        return True
    except Exception as e:
        print(f"Proxy connection failed: {str(e)}")
        return False

def make_request_with_proxy(url, headers=None, max_retries=3, session=None, timeout=60, verify=False):
    for attempt in range(max_retries):
        try:
            if not headers:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                    'Accept': 'application/json, text/plain, */*',
                    'Accept-Language': 'en-US,en;q=0.9',
                    'Referer': 'https://www.nasdaq.com/',
                    'Origin': 'https://www.nasdaq.com',
                }

            if session:
                response = session.get(url, headers=headers, proxies={'http': proxy, 'https': proxy}, timeout=timeout, verify=verify)
            else:
                response = requests.get(url, headers=headers, proxies={'http': proxy, 'https': proxy}, timeout=timeout, verify=verify)
            
            response.raise_for_status()
            logging.info(f"Successfully fetched data from {url}")
            return response

        except Timeout:
            logging.warning(f"Attempt {attempt + 1} timed out")
        except SSLError:
            logging.warning(f"Attempt {attempt + 1} failed due to SSL error")
        except RequestException as e:
            logging.warning(f"Attempt {attempt + 1} failed: {str(e)}")
        
        if attempt == max_retries - 1:
            logging.error(f"All {max_retries} attempts failed for {url}")
            raise
        
        # Exponential backoff
        sleep_time = (2 ** attempt) + random.uniform(0, 1)
        logging.info(f"Retrying in {sleep_time:.2f} seconds...")
        time.sleep(sleep_time)
    
    return None

def fetch_ip():
    url = "https://ip.smartproxy.com/json"
    try:
        response = requests.get(url, proxies=proxies, timeout=10)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.RequestException as e:
        print(f"Error: {e}")
        return None

if __name__ == "__main__":
    proxy_test = test_proxy_connection()
    if proxy_test:
        print("Proxy connection successful.")
        ip_info = fetch_ip()
        print(f"IP info: {ip_info}")
    else:
        print("Proxy connection failed.")
