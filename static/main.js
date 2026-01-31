// main.js

console.log('main.js loaded');

function addToWatchlist(button) {
    var row = button.closest('tr');
    var item = {
        ticker: row.cells[0].textContent,
        stock_price: row.cells[1].textContent,
        side: row.cells[2].textContent,
        short_strike: row.cells[3].textContent,
        long_strike: row.cells[4].textContent,
        execution: row.cells[5].textContent,
        ror: row.cells[6].textContent,
        pop: row.cells[7].textContent,
        ev: row.cells[8].textContent,
        composite_score: row.cells[9].textContent,
        expiration_date: document.getElementById('expiration_date').value,
        // We're not capturing max_pain_strike here as it's not in the table
    };

    console.log('Item being added to watchlist:', item);  // Add this line for debugging

    var tradeKey = `${item.ticker}-${item.side}-${item.short_strike}-${item.long_strike}-${item.expiration_date}`;
    
    fetch('/add_to_watchlist', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify(item),
    })
    .then(response => response.json())
    .then(data => {
        console.log('Watchlist response:', data);
        if (data.status === 'success') {
            button.textContent = '✅';
            button.disabled = true;
            saveAddedTrade(tradeKey);
            // Update the watchlist count
            if (data.watchlist_count !== undefined) {
                updateWatchlistCount(data.watchlist_count);
            }
            showMessage('Trade added to watchlist successfully', 'success');
        } else {
            button.textContent = 'Add';
            button.disabled = false;
            showMessage(data.message, 'error');
        }
    })
    .catch((error) => {
        console.error('Error:', error);
        button.textContent = 'Add';
        button.disabled = false;
        showMessage('An error occurred while adding to watchlist', 'error');
    });
}

function showMessage(message, type) {
    var messageDiv = document.getElementById('message-div');
    if (!messageDiv) {
        messageDiv = document.createElement('div');
        messageDiv.id = 'message-div';
        messageDiv.style.position = 'fixed';
        messageDiv.style.top = '10px';
        messageDiv.style.left = '10px';
        messageDiv.style.padding = '10px';
        messageDiv.style.borderRadius = '5px';
        messageDiv.style.zIndex = '1000';
        messageDiv.style.maxWidth = '300px';
        document.body.appendChild(messageDiv);
    }

    messageDiv.textContent = message;
    messageDiv.className = type;

    switch (type) {
        case 'success':
            messageDiv.style.backgroundColor = '#4CAF50';
            messageDiv.style.color = 'white';
            break;
        case 'error':
            messageDiv.style.backgroundColor = '#f44336';
            messageDiv.style.color = 'white';
            break;
        case 'info':
            messageDiv.style.backgroundColor = '#2196F3';
            messageDiv.style.color = 'white';
            break;
        case 'warning':
            messageDiv.style.backgroundColor = '#ff9800';
            messageDiv.style.color = 'white';
            break;
        default:
            messageDiv.style.backgroundColor = '#333';
            messageDiv.style.color = 'white';
    }

    messageDiv.style.display = 'block';

    setTimeout(() => {
        messageDiv.style.display = 'none';
    }, 3000);
}


function saveAddedTrade(tradeKey) {
    let addedTrades = JSON.parse(localStorage.getItem('addedTrades') || '[]');
    if (!addedTrades.includes(tradeKey)) {
        addedTrades.push(tradeKey);
        localStorage.setItem('addedTrades', JSON.stringify(addedTrades));
    }
}

function updateAddToWatchlistButtons() {
    let addedTrades = JSON.parse(localStorage.getItem('addedTrades') || '[]');
    let buttons = document.querySelectorAll('button[onclick^="addToWatchlist"]');
    
    buttons.forEach(button => {
        var row = button.closest('tr');
        var tradeKey = `${row.cells[0].textContent}-${row.cells[1].textContent}-${row.cells[2].textContent}-${row.cells[3].textContent}-${document.querySelector('select[name="expiration_date"]').value}`;
        
        if (addedTrades.includes(tradeKey)) {
            button.textContent = '✅';
            button.disabled = true;
        }
    });
}

function clearScannerResults() {
    fetch('/clear_scanner_results', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
    })
    .then(response => response.json())
    .then(data => {
        if (data.status === 'success') {
            var resultsTable = document.querySelector('#options-table tbody');
            if (resultsTable) {
                resultsTable.innerHTML = '';
            }
            updateTradeCount('options-table');
            // Hide the "Add All Results to Watchlist" button
            const addAllResultsButton = document.getElementById('add-all-results');
            if (addAllResultsButton) {
                addAllResultsButton.style.display = 'none';
            }
            localStorage.removeItem('addedTrades');
        } else {
            console.error('Failed to clear results');
        }
    })
    .catch(error => {
        console.error('Error:', error);
    });
}
function fetchCachedData() {
    showLoading();
    fetch('/fetch_cached_watchlist_data', {
        method: 'POST',
    })
    .then(response => response.json())
    .then(data => {
        updateWatchlistTable(data);
        sortTableByScoreOnLoad('watchlist-table', 15);
        hideLoading();
    })
    .catch(error => {
        console.error('Error:', error);
        hideLoading();
    });
}

function fetchLiveData() {
    showLoading();
    fetch('/fetch_live_watchlist_data', {
        method: 'POST',
    })
    .then(response => response.json())
    .then(data => {
        updateWatchlistTable(data);
        sortTableByScoreOnLoad('watchlist-table', 15);
        hideLoading();
    })
    .catch(error => {
        console.error('Error:', error);
        hideLoading();
    });
}

function updateWatchlistTable(data) {
    const table = document.getElementById('watchlist-table');
    if (!table) {
        console.log("Watchlist table not found");
        return;
    }
    const tbody = table.querySelector('tbody');
    if (!tbody) {
        console.log("Watchlist table body not found");
        return;
    }
    data.forEach(item => {
        if (!item || !item.id) {
            console.log("Invalid item in data:", item);
            return; // Skip this item
        }
        const row = tbody.querySelector(`tr[data-item-id="${item.id}"]`);
        if (row) {
            // Update ticker cell class
            row.cells[0].className = `ticker-cell ${item.side.toLowerCase() === 'call' ? 'call-trade' : 'put-trade'}`;
            row.cells[0].textContent = item.ticker;
            
            row.cells[1].textContent = item.side;
            row.cells[2].textContent = item.current_stock_price || '---';
            row.cells[3].textContent = item.short_strike ? `${item.short_strike}` : '---';
            row.cells[4].textContent = item.long_strike ? `${item.long_strike}` : '---';
            row.cells[5].textContent = item.pop ? `${item.pop}` : '---';
            row.cells[6].textContent = item.ror ? `${item.ror}` : '---';
            row.cells[7].textContent = item.ror2 ? `${item.ror2}` : '---';
            row.cells[8].textContent = item.ev || '---';
            row.cells[9].textContent = item.ev2 || '---';
            row.cells[10].textContent = item.execution || '---';
            row.cells[11].textContent = formatMinCredit(item.min_credit);
            row.cells[12].textContent = item.current_mid || '---';
            row.cells[13].textContent = item.implied_volatility || '---';
            row.cells[14].textContent = item.max_pain_strike || '---';
            row.cells[15].textContent = item.composite_score !== null && item.composite_score !== undefined
                ? parseFloat(item.composite_score).toFixed(1)
                : 'N/A';
            
            // Update RSI cell
            const rsiCell = row.cells[16];
            rsiCell.textContent = item.rsi !== null ? Math.round(item.rsi) : 'N/A';
            rsiCell.className = `rsi-cell ${item.trend === 'bullish' ? 'bullish' : 'bearish'}`;
            
            // Update % Change cell
            const changeCell = row.cells[17];
            if (item.latest_intraday_change !== null) {
                const change = parseFloat(item.daily_change);
                changeCell.textContent = `${change.toFixed(2)}%`;
                changeCell.className = `change-cell ${change >= 0 ? 'positive' : 'negative'}`;
            } else {
                changeCell.textContent = 'N/A';
                changeCell.className = 'change-cell';
            }
            
            row.cells[18].textContent = item.expiration_date ? item.expiration_date.split('-').slice(1).join('/') : '---';
            row.cells[19].textContent = item.days_until_er || 'N/A';  // Adjust the index as needed
        }
    });
    
    console.log("Updated watchlist data:", data);
    updateTradeCount('watchlist-table');
    
    // Cache the data
    localStorage.setItem('watchlistData', JSON.stringify(data));
    
    // Save data to file
    fetch('/save_watchlist_cache', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify(data),
    });
}


function formatMinCredit(value) {
    if (!value) return '---';
    if (value.startsWith('-')) {
        return `-${value.slice(1)}`;
    }
    return `${value}`;
}

function loadCachedWatchlistData() {
    const cachedData = localStorage.getItem('watchlistData');
    if (cachedData) {
        const data = JSON.parse(cachedData);
        updateWatchlistTable(data);
    }
}

function fetchAndAddAll() {
    const marketStatus = document.getElementById('market-status').textContent;
    if (marketStatus !== 'Open') {
        console.log('Market is closed, skipping fetch');
        showMessage('Market is closed, skipping fetch', 'warning');
        return;
    }
    showLoading();
    
    var form = document.querySelector('form');
    var formData = new FormData(form);
    formData.append('fetch_and_add_all', 'true');
    formData.append('is_auto_fetch', 'true');

    fetch('/research', {
        method: 'POST',
        body: formData
    })
    .then(response => {
        if (response.status === 409) {
            hideLoading();
            showMessage('A fetch operation is already in progress. Please wait for it to complete.', 'warning');
            throw new Error('Fetch in progress');
        }
        return response.json();
    })
    .then(data => {
        hideLoading();
        if (data.status === 'success') {
            updateWatchlistCount(data.watchlist_count);
            showMessage(`Added ${data.added_count} new items to watchlist (Total: ${data.watchlist_count})`, 'success');
            // After successful addition, fetch and update the watchlist
            fetchCachedData();
        } else {
            showMessage('Error: ' + (data.message || 'Unknown error'), 'error');
        }
    })
    .catch(error => {
        if (error.message !== 'Fetch in progress') {
            hideLoading();
            console.error('Fetch error:', error);
            showMessage(`An error occurred while fetching and adding to watchlist: ${error.message}`, 'error');
        }
    });
}


function updateResultsTable(optionsData) {
    const table = document.getElementById('options-table');
    const tbody = table.querySelector('tbody');
    tbody.innerHTML = ''; // Clear existing rows

    optionsData.forEach(row => {
        const tr = document.createElement('tr');
        tr.innerHTML = `
            <td>${row.ticker}</td>
            <td>${row.stock_price}</td>
            <td>${row.side}</td>
            <td>${row.short_strike}</td>
            <td>${row.long_strike}</td>
            <td>${row.execution}</td>
            <td>${row.ror}</td>
            <td>${row.pop}</td>
            <td>${row.ev}</td>
            <td>${row.composite_score !== null ? 
            (typeof row.composite_score === 'string' ? 
                row.composite_score : 
                parseFloat(row.composite_score).toFixed(1)
            ) : 'N/A'}</td>
            <td><button onclick="addToWatchlist(this)">Add</button></td>
        `;
        tbody.appendChild(tr);
    });

    // Update the trade count
    var tradeCountElement = document.getElementById('trade-count');
    if (tradeCountElement) {
        var currentCount = tradeCountElement.textContent.split('/');
        var newCount = tbody.rows.length;
        var totalTrades = optionsData.total_trades_considered || currentCount[1] || newCount;
        tradeCountElement.textContent = newCount + '/' + totalTrades;
    }
    sortTableByScoreOnLoad();
    updateAddToWatchlistButtons();
}

function addTickersFromCategory(category) {
    event.preventDefault();
    console.log('Adding tickers for category:', category);
    const tickers = window.tickerCategories[category] || [];
    if (tickers.length === 0) {
        console.error('No tickers found for category:', category);
        return;
    }
    
    var tickersInput = document.getElementById('tickers');
    if (tickersInput) {
        var currentTickers = tickersInput.value.split(/[,\s]+/).map(t => t.trim()).filter(t => t !== '');
        tickers.forEach(ticker => {
            if (!currentTickers.includes(ticker)) {
                currentTickers.push(ticker);
            }
        });
        tickersInput.value = currentTickers.join(', ');
        console.log('Updated tickers input:', tickersInput.value);
        updateTokenEstimate();
    } else {
        console.error('Tickers input not found');
    }
}

function populateCategoryButtons() {
    const categoryButtons = document.getElementById('category-buttons');
    
    // Store the existing earnings buttons
    const earningsThisWeekButton = document.getElementById('earnings-this-week');
    const earningsNextWeekButton = document.getElementById('earnings-next-week');
    
    // Clear existing buttons, except for the earnings buttons
    categoryButtons.innerHTML = '';
    
    // Re-add the earnings buttons
    if (earningsThisWeekButton) categoryButtons.appendChild(earningsThisWeekButton);
    if (earningsNextWeekButton) categoryButtons.appendChild(earningsNextWeekButton);
    
    // Add other category buttons
    for (const category in tickerCategories) {
        if (category !== 'EARNINGS') { // Skip the EARNINGS category if it exists
            const button = document.createElement('button');
            button.textContent = category;
            button.className = 'category-button';
            button.onclick = (event) => addTickersFromCategory(category, event);
            categoryButtons.appendChild(button);
        }
    }
}


function toggleHideableColumns() {
    const currentPage = getCurrentPage();
    if (currentPage !== 'watchlist') {
        console.log('Not on watchlist page, skipping toggle');
        return;
    }

    const hideColumnsCheckbox = document.getElementById('hideColumns');
    if (!hideColumnsCheckbox) {
        console.log('Hide Columns checkbox not found on watchlist page');
        return;
    }
    const hideColumns = hideColumnsCheckbox.checked;
    const hideableColumns = document.querySelectorAll('.hideable');
    hideableColumns.forEach(column => {
        if (column.tagName === 'TH' || column.tagName === 'TD') {
            column.style.display = hideColumns ? 'none' : '';
        }
    });
    console.log('Toggled hideable columns. Hide columns:', hideColumns);
}

function startAutoFetch(interval) {
    console.log('startAutoFetch called with interval:', interval);
    const marketStatus = document.getElementById('market-status').textContent;
    
    if (marketStatus === 'Open') {
        fetchAndAddAll(); // Immediately fetch data when starting

        autoFetchInterval = setInterval(() => {
            console.log('Auto-fetch interval triggered');
            const currentMarketStatus = document.getElementById('market-status').textContent;
            if (currentMarketStatus === 'Open') {
                fetchAndAddAll();
            } else {
                console.log('Market closed during auto-fetch, rescheduling');
                stopAutoFetch();
                scheduleAutoFetch(interval);
            }
        }, interval);

        const button = document.getElementById('toggle-auto-fetch');
        button.textContent = 'Stop Auto Fetch';
        button.classList.remove('button-secondary', 'button-warning');
        button.classList.add('button-danger');
    } else {
        console.log('Market is closed, rescheduling auto-fetch');
        scheduleAutoFetch(interval);
    }
}

function updateVisibility() {
    toggleHideableColumns();
}

function initializeAfterUpdate() {
    updateTradeCount('watchlist-table');
    updateRefreshCost();
    initializeHideColumns();
    sortTableByScoreOnLoad('watchlist-table', 15); // Adjust the column index if needed
    
    // Re-attach event listeners
    const hideColumnsCheckbox = document.getElementById('hideColumns');
    if (hideColumnsCheckbox) {
        hideColumnsCheckbox.addEventListener('change', toggleHideableColumns);
        toggleHideableColumns(); // Initial call to set the initial state
    }

    // Reinitialize the timer
    initMarketInfo();
}

function sortTableByScoreOnLoad() {
    const table = document.getElementById('options-table');
    if (table) {
        const scoreColumnIndex = 9; // Adjust this index if needed
        sortTable(scoreColumnIndex, 'options-table', true);
    }
}

function getCurrentPage() {
    if (document.getElementById('watchlist-table')) {
        return 'watchlist';
    } else if (document.getElementById('options-table')) {
        return 'research';
    } else {
        return 'unknown';
    }
}
document.addEventListener('DOMContentLoaded', function() {
    console.log('DOM fully loaded');
    const currentPage = getCurrentPage();

    if (currentPage === 'research') {
        sortTableByScoreOnLoad();
        hideLoading();
        updateVisibility();
        if (document.getElementById('options-table')) {
            sortTableByScoreOnLoad('options-table', 15);
        }
        updateTradeCount('options-table');
        populateCategoryButtons();
        
        // Set up earnings buttons
        const earningsThisWeekButton = document.getElementById('earnings-this-week');
        const earningsNextWeekButton = document.getElementById('earnings-next-week');
        
        if (earningsThisWeekButton) {
            earningsThisWeekButton.addEventListener('click', (event) => fetchUpcomingEarnings('this_week', event));
        }
        
        if (earningsNextWeekButton) {
            earningsNextWeekButton.addEventListener('click', (event) => fetchUpcomingEarnings('next_week', event));
        }
        
        initAutoFetch(); // Only call this on the research page
    } else if (currentPage === 'watchlist') {
        hideLoading();
        updateVisibility();
        updateTradeCount('watchlist-table');
        loadCachedWatchlistData();
        initializeHideColumns();
    }

    // Common initializations for both pages
    var clearTickersButton = document.querySelector('button[onclick="clearTickers()"]');
    if (clearTickersButton) {
        clearTickersButton.addEventListener('click', clearTickers);
    }

    var tickersInput = document.getElementById('tickers');
    if (tickersInput) {
        tickersInput.addEventListener('input', updateTokenEstimate);
        updateTokenEstimate();
    }

    if (document.getElementById('watchlist-table')) {
        var initialCount = parseInt(document.getElementById('watchlist-count').textContent);
        updateRefreshCost(initialCount);
    }

    var fetchAndAddAllButton = document.getElementById('fetch-and-add-all');
    if (fetchAndAddAllButton) {
        fetchAndAddAllButton.addEventListener('click', fetchAndAddAll);
    }

    var form = document.querySelector('form');
    if (form) {
        form.onsubmit = function() {
            showLoading();
            return true;
        };
    }

    const toggleAutoFetchButton = document.getElementById('toggle-auto-fetch');
    if (toggleAutoFetchButton) {
        toggleAutoFetchButton.addEventListener('click', toggleAutoFetch);
    }

    updateAddToWatchlistButtons();
    initMarketInfo();
});

function fetchUpcomingEarnings(period, event) {
    event.preventDefault();
    fetch(`/get_upcoming_earnings/${period}`)
        .then(response => response.json())
        .then(tickers => {
            const tickersInput = document.getElementById('tickers');
            if (tickersInput) {
                let currentTickers = tickersInput.value.split(/[,\s]+/).map(t => t.trim()).filter(t => t !== '');
                let addedCount = 0;
                tickers.forEach(ticker => {
                    if (!currentTickers.includes(ticker)) {
                        currentTickers.push(ticker);
                        addedCount++;
                    }
                });
                tickersInput.value = currentTickers.join(', ');
                updateTokenEstimate();
                showMessage(`Added ${addedCount} tickers with upcoming earnings for ${period.replace('_', ' ')}`, 'success');
            }
        })
        .catch(error => {
            console.error('Error fetching upcoming earnings:', error);
            showMessage('Error fetching upcoming earnings', 'error');
        });
}


function initializeHideColumns() {
    const hideColumnsCheckbox = document.getElementById('hideColumns');
    if (hideColumnsCheckbox) {
        hideColumnsCheckbox.addEventListener('change', toggleHideableColumns);
        // Set initial state
        hideColumnsCheckbox.checked = true;
        toggleHideableColumns();
        console.log('Hide Columns checkbox initialized');
    } else {
        console.log('Hide Columns checkbox not found on watchlist page');
    }
}

function updateWatchlistData() {
    showLoading();
    fetch('/fetch_cached_watchlist_data', {
        method: 'POST',
    })
    .then(response => response.json())
    .then(data => {
        updateWatchlistTable(data);
        hideLoading();
    })
    .catch(error => {
        console.error('Error:', error);
        hideLoading();
    });
}

function updateAutoFetchButton() {
    const marketStatus = document.getElementById('market-status').textContent;
    const button = document.getElementById('toggle-auto-fetch');
    
    if (marketStatus === 'Open' && scheduledStart) {
        clearTimeout(scheduledStart);
        scheduledStart = null;
        startAutoFetch(parseInt(document.getElementById('auto_fetch_interval').value) * 1000);
    }
}

function initAutoFetch() {
    const intervalSelect = document.getElementById('auto_fetch_interval');
    const toggleButton = document.getElementById('toggle-auto-fetch');

    // Load saved interval from localStorage or use default
    const savedInterval = localStorage.getItem('autoFetchInterval') || intervalSelect.dataset.default;
    intervalSelect.value = savedInterval;

    // Update button state based on selected interval
    updateAutoFetchButtonState();

    // Add event listener for interval changes
    intervalSelect.addEventListener('change', function() {
        localStorage.setItem('autoFetchInterval', this.value);
        updateAutoFetchButtonState();
    });
}

function updateAutoFetchButtonState(state) {
    const intervalSelect = document.getElementById('auto_fetch_interval');
    const button = document.getElementById('toggle-auto-fetch');

    // Handle visibility based on interval selection
    if (intervalSelect.value === 'off') {
        button.style.display = 'none';
    } else {
        button.style.display = 'inline-block';
    }

    // Handle button state
    if (state) {
        switch (state) {
            case 'running':
                button.textContent = 'Stop Auto Fetch';
                button.classList.remove('button-secondary', 'button-warning');
                button.classList.add('button-danger');
                break;
            case 'scheduled':
                button.textContent = 'Cancel Scheduled Start';
                button.classList.remove('button-secondary', 'button-danger');
                button.classList.add('button-warning');
                break;
            case 'stopped':
            default:
                button.textContent = 'Start Auto Fetch';
                button.classList.remove('button-danger', 'button-warning');
                button.classList.add('button-secondary');
                break;
        }
    }
}


function addAllResults() {
    console.log("addAllResults function called");
    const addAllResultsButton = document.getElementById('add-all-results');
    updateButtonState(addAllResultsButton, true);
    fetch('/add_all_results', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
        },
    })
    .then(response => {
        console.log("Response received:", response);
        return response.json();
    })
    .then(data => {
        console.log("Data received:", data);
        updateButtonState(addAllResultsButton, false);
        if (data.status === 'success') {
            showMessage(`Added ${data.added_count} items to watchlist`, 'success');
            updateWatchlistCount(data.watchlist_count);
            
            // Update the "Add" buttons for all rows
            const table = document.getElementById('options-table');
            const rows = table.getElementsByTagName('tbody')[0].getElementsByTagName('tr');
            for (let row of rows) {
                const addButton = row.querySelector('button');
                if (addButton) {
                    addButton.textContent = '✅';
                    addButton.disabled = true;
                }
            }
        } else {
            showMessage('Error: ' + (data.message || 'Failed to add all results'), 'error');
        }
    })
    .catch(error => {
        console.error('Error:', error);
        updateButtonState(addAllResultsButton, false);
        showMessage('An error occurred while adding results to watchlist', 'error');
    });
}

function getCurrentPage() {
    if (document.getElementById('watchlist-table')) {
        return 'watchlist';
    } else if (document.getElementById('options-table')) {
        return 'research';
    } else {
        return 'unknown';
    }
}let autoFetchInterval;
let scheduledStart;

function toggleAutoFetch() {
    const button = document.getElementById('toggle-auto-fetch');
    const intervalSelect = document.getElementById('auto_fetch_interval');
    const marketStatus = document.getElementById('market-status').textContent;

    if (intervalSelect.value === 'off') {
        showMessage('Please select a valid interval before starting auto-fetch.', 'warning');
        return;
    }

    if (!autoFetchInterval && !scheduledStart) {
        const interval = parseInt(intervalSelect.value) * 1000;
        if (marketStatus === 'Open') {
            startAutoFetch(interval);
        } else {
            scheduleAutoFetch(interval);
        }
    } else {
        stopAutoFetch();
    }
}


function updateAutoFetchButton() {
    const marketStatus = document.getElementById('market-status').textContent;
    
    if (marketStatus === 'Open' && scheduledStart) {
        clearTimeout(scheduledStart);
        scheduledStart = null;
        const interval = parseInt(document.getElementById('auto_fetch_interval').value) * 1000;
        startAutoFetch(interval);
    }
}

function getNextMarketOpenTime() {
    const now = new Date();
    
    // Convert current time to Eastern Time
    const estNow = new Date(now.toLocaleString('en-US', { timeZone: 'America/New_York' }));
    
    // Set the next market open time to 9:30 AM ET (not 3:30 AM)
    let nextOpen = new Date(estNow);
    nextOpen.setHours(9, 30, 0, 0);

    // If the current time is past 9:30 AM ET, set nextOpen to the next day
    if (estNow > nextOpen) {
        nextOpen.setDate(nextOpen.getDate() + 1);
    }

    // Adjust for weekends
    while (nextOpen.getDay() === 0 || nextOpen.getDay() === 6) {
        nextOpen.setDate(nextOpen.getDate() + 1);
    }

    return nextOpen;
}

function scheduleAutoFetch(interval) {
    const nextMarketOpen = getNextMarketOpenTime();
    const now = new Date();
    const timeUntilOpen = nextMarketOpen.getTime() - now.getTime();

    const formattedNextOpen = nextMarketOpen.toLocaleString('en-US', { 
        timeZone: 'America/New_York',
        weekday: 'short',
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        hour: 'numeric',
        minute: 'numeric',
        second: 'numeric',
        timeZoneName: 'short'
    });

    // Calculate hours, minutes, and seconds until start
    const hours = Math.floor(timeUntilOpen / (1000 * 60 * 60));
    const minutes = Math.floor((timeUntilOpen % (1000 * 60 * 60)) / (1000 * 60));
    const seconds = Math.floor((timeUntilOpen % (1000 * 60)) / 1000);

    console.log(`Auto-fetch scheduled to start in ${hours} hours, ${minutes} minutes, and ${seconds} seconds`);
    console.log(`Exact start time (ET): ${formattedNextOpen}`);

    showMessage(`Auto-fetch scheduled to start at market open: ${formattedNextOpen}`, 'info');

    if (scheduledStart) {
        clearTimeout(scheduledStart);
    }

    scheduledStart = setTimeout(() => {
        console.log('Scheduled auto-fetch starting now');
        scheduledStart = null;
        startAutoFetch(interval);
    }, timeUntilOpen);

    updateAutoFetchButtonState('scheduled');

    // Clear existing countdown interval if it exists
    if (window.countdownIntervalId) {
        clearInterval(window.countdownIntervalId);
    }

    // Log countdown every minute
    window.countdownIntervalId = setInterval(() => {
        const currentTime = new Date();
        const remainingTime = nextMarketOpen.getTime() - currentTime.getTime();
        if (remainingTime <= 0) {
            clearInterval(window.countdownIntervalId);
            console.log('Auto-fetch should be starting now');
        } else {
            const remainingHours = Math.floor(remainingTime / (1000 * 60 * 60));
            const remainingMinutes = Math.floor((remainingTime % (1000 * 60 * 60)) / (1000 * 60));
            const remainingSeconds = Math.floor((remainingTime % (1000 * 60)) / 1000);
            console.log(`Time until auto-fetch starts: ${remainingHours}h ${remainingMinutes}m ${remainingSeconds}s`);
        }
    }, 600000); // Log every minute
}

let nextAutoFetchTime = null;

function updateNextAutoFetchCountdown() {
    const countdownElement = document.getElementById('next-auto-fetch-countdown');
    const infoContainer = document.getElementById('auto-fetch-info');
    if (!countdownElement || !infoContainer) return;

    if (!nextAutoFetchTime) {
        infoContainer.style.display = 'none';
        return;
    }

    infoContainer.style.display = 'block';
    const now = new Date();
    const timeUntilFetch = nextAutoFetchTime - now;

    if (timeUntilFetch <= 0) {
        countdownElement.textContent = 'Fetching...';
        return;
    }

    const hours = Math.floor(timeUntilFetch / (1000 * 60 * 60));
    const minutes = Math.floor((timeUntilFetch % (1000 * 60 * 60)) / (1000 * 60));
    const seconds = Math.floor((timeUntilFetch % (1000 * 60)) / 1000);

    countdownElement.textContent = `${hours.toString().padStart(2, '0')}:${minutes.toString().padStart(2, '0')}:${seconds.toString().padStart(2, '0')}`;
}

function scheduleNextAutoFetchCountdown(interval) {
    nextAutoFetchTime = new Date(Date.now() + interval);
    updateNextAutoFetchCountdown(); // Immediate update to show the info box
}

function startAutoFetch(interval) {
    console.log('startAutoFetch called with interval:', interval);
    const marketStatus = document.getElementById('market-status').textContent;
    
    if (marketStatus === 'Open') {
        fetchAndAddAll(); // Immediately fetch data when starting
        scheduleNextAutoFetchCountdown(interval);

        autoFetchInterval = setInterval(() => {
            console.log('Auto-fetch interval triggered');
            const currentMarketStatus = document.getElementById('market-status').textContent;
            if (currentMarketStatus === 'Open') {
                fetchAndAddAll();
                scheduleNextAutoFetchCountdown(interval);
            } else {
                console.log('Market closed during auto-fetch, stopping');
                stopAutoFetch();
            }
        }, interval);

        updateAutoFetchButtonState('running');
    } else {
        console.log('Market is closed, scheduling auto-fetch');
        scheduleAutoFetch(interval);
    }
}

function stopAutoFetch() {
    if (autoFetchInterval) {
        clearInterval(autoFetchInterval);
        autoFetchInterval = null;
    }
    if (scheduledStart) {
        clearTimeout(scheduledStart);
        scheduledStart = null;
    }
    nextAutoFetchTime = null; // Reset the next auto-fetch time
    updateNextAutoFetchCountdown(); // This will hide the info box

    updateAutoFetchButtonState('stopped');
    showMessage('Auto-fetch stopped', 'info');
}
function updateTimers() {
    updateTimer();
    updateResetTimer();
    updateAutoFetchButton();
    updateNextAutoFetchCountdown();
}

function initMarketInfo() {
    if (window.timerInterval) {
        clearInterval(window.timerInterval);
    }
    updateTimers(); // Update immediately when initialized
    window.timerInterval = setInterval(updateTimers, 1000); // Update every second
}

function setupWatchlistUpdates() {
    const eventSource = new EventSource('/watchlist_updates');
    eventSource.onmessage = function(event) {
        if (event.data === 'update') {
            fetchCachedData();  // Or fetchCachedData(), depending on your preference
        }
    };
}