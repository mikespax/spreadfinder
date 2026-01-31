// utils.js

// Utility Functions
function addTicker(ticker) {
    console.log('addTicker called with:', ticker);
    var tickersInput = document.getElementById('tickers');
    if (!tickersInput) {
        console.error('Tickers input not found');
        return;
    }
    var currentTickers = tickersInput.value.split(',').map(t => t.trim()).filter(t => t !== '');
    if (!currentTickers.includes(ticker)) {
        currentTickers.push(ticker);
        tickersInput.value = currentTickers.join(', ');
        console.log('Updated tickers input:', tickersInput.value);
        updateTokenEstimate();
    } else {
        console.log('Ticker already present:', ticker);
    }
}

function clearTickers() {
    document.getElementById('tickers').value = '';
    updateTokenEstimate();
    
    fetch('/research', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/x-www-form-urlencoded',
        },
        body: 'clear_tickers=true'
    }).then(response => {
        if (response.ok) {
            console.log('Tickers cleared from session');
        } else {
            console.error('Failed to clear tickers from session');
        }
    });
}


function updateTokenEstimate() {
    console.log('updateTokenEstimate called');
    var tickers = document.getElementById('tickers').value.split(/[,\s]+/).filter(t => t.trim() !== '');
    var tokenEstimate = tickers.length * 3;
    document.getElementById('token-estimate').textContent = `${tokenEstimate}`;
}



function updateTradeCount(tableId) {
    console.log("Updating trade count for table: " + tableId);
    var table = document.getElementById(tableId);
    if (table && table.tBodies.length > 0) {
        var rowCount = table.tBodies[0].rows.length;
        console.log("Row count: " + rowCount);
        var countElement = document.getElementById('trade-count');
        if (countElement) {
            var currentCount = countElement.textContent.split('/');
            var totalTrades = currentCount[1] || rowCount;  // Use existing total if available
            countElement.textContent = rowCount + '/' + totalTrades;
            console.log("Updated count element with value: " + countElement.textContent);
        } else {
            console.log("Count element not found for table: " + tableId);
        }
    } else {
        console.log("Table not found or has no tbody: " + tableId);
    }
}

function showLoading() {
    var loadingScreen = document.getElementById('loading-screen');
    if (loadingScreen) {
        loadingScreen.style.display = 'block';
    }
}

function hideLoading() {
    var loadingScreen = document.getElementById('loading-screen');
    if (loadingScreen) {
        loadingScreen.style.display = 'none';
    }
}


function downloadCSV() {
    var csv = [];
    var rows = document.querySelectorAll("table tr");
    
    for (var i = 0; i < rows.length; i++) {
        var row = [], cols = rows[i].querySelectorAll("td, th");
        
        for (var j = 0; j < cols.length; j++) 
            row.push(cols[j].innerText);
        
        csv.push(row.join(","));        
    }

    var csvFile = new Blob([csv.join("\n")], {type: "text/csv"});
    var downloadLink = document.createElement("a");
    downloadLink.download = "watchlist.csv";
    downloadLink.href = window.URL.createObjectURL(csvFile);
    downloadLink.style.display = "none";
    document.body.appendChild(downloadLink);
    downloadLink.click();
}

function clearWatchlist() {
    fetch('/clear_watchlist', {
        method: 'POST',
    })
    .then(response => response.json())
    .then(data => {
        if (data.status === 'success') {
            var table = document.getElementById('watchlist-table');
            if (table && table.tBodies.length > 0) {
                table.tBodies[0].innerHTML = '';
                updateRefreshCost(0);
            }
            updateWatchlistCount(data.watchlist_count);
        }
    })
    .catch((error) => {
        console.error('Error:', error);
    });
}


function removeFromWatchlist(itemId) {
    fetch('/remove_from_watchlist/' + itemId, {
        method: 'POST',
    })
    .then(response => response.json())
    .then(data => {
        if (data.status === 'success') {
            var row = document.querySelector(`tr[data-item-id="${itemId}"]`);
            if (row) {
                row.remove();
                updateRefreshCost();
            }
            updateWatchlistCount(data.watchlist_count);
        }
    })
    .catch((error) => {
        console.error('Error:', error);
    });
}

function sortTable(n, tableId, initialSort = false) {
    var table, tbody, rows, switching, i, x, y, shouldSwitch, dir, switchcount = 0;
    table = document.getElementById(tableId);
    tbody = table.getElementsByTagName("tbody")[0];
    switching = true;
    dir = "asc";

    while (switching) {
        switching = false;
        rows = tbody.rows;
        for (i = 0; i < (rows.length - 1); i++) {
            shouldSwitch = false;
            x = rows[i].getElementsByTagName("TD")[n];
            y = rows[i + 1].getElementsByTagName("TD")[n];
            
            var xContent, yContent;
            
            if (n === 1 || n === 3 || n === 4 || n === 5 || n === 6 || n === 7 || n === 8 || n === 9 || n === 10 || n === 11 || n === 12 || n === 13 || n === 14 || n === 15 || n === 16 || n === 17) {
                xContent = x.innerHTML.trim() === 'N/A' ? -Infinity : parseFloat(x.innerHTML.replace(/[^0-9.-]/g, ''));
                yContent = y.innerHTML.trim() === 'N/A' ? -Infinity : parseFloat(y.innerHTML.replace(/[^0-9.-]/g, ''));
            } else {
                xContent = x.innerHTML.toLowerCase();
                yContent = y.innerHTML.toLowerCase();
            }
            
            if (dir == "asc") {
                if (xContent > yContent) {
                    shouldSwitch = true;
                    break;
                }
            } else if (dir == "desc") {
                if (xContent < yContent) {
                    shouldSwitch = true;
                    break;
                }
            }
        }
        if (initialSort) {
            dir = "desc";
        }
        if (shouldSwitch) {
            rows[i].parentNode.insertBefore(rows[i + 1], rows[i]);
            switching = true;
            switchcount++;
        } else {
            if (switchcount == 0 && dir == "asc") {
                dir = "desc";
                switching = true;
            }
        }
    }
    updateTradeCount(tableId);
}


function sortTableByScoreOnLoad(tableId, scoreColumnIndex) {
    console.log(`sortTableByScoreOnLoad called for ${tableId}`);
    const table = document.getElementById(tableId);
    if (table) {
        console.log(`${tableId} found, sorting...`);
        sortTable(scoreColumnIndex, tableId, true);
    } else {
        console.log(`${tableId} not found`);
    }
}

function updateRefreshCost(count) {
    var table = document.getElementById('watchlist-table');
    var rowCount = count !== undefined ? count : (table && table.tBodies.length > 0 ? table.tBodies[0].rows.length : 0);
    var useLiveDataInput = document.querySelector('input[name="use_live_data"]');
    var useLiveData = useLiveDataInput ? useLiveDataInput.value === 'true' : false;
    var tokenEstimate = rowCount * (useLiveData ? 40 : 4); // 40 for live data, 4 for cached
    var tokenEstimateElement = document.getElementById('token-estimate');
    var watchlistCountElement = document.getElementById('watchlist-count');
    if (tokenEstimateElement) {
        tokenEstimateElement.textContent = tokenEstimate;
    }
    if (watchlistCountElement) {
        watchlistCountElement.textContent = rowCount;
    }
    console.log(`Updated refresh cost: ${tokenEstimate} tokens for ${rowCount} trades (${useLiveData ? 'live' : 'cached'} data)`);
}



function updateWatchlistCount(count) {
    const watchlistCountElement = document.getElementById('watchlist-count');
    if (watchlistCountElement) {
        watchlistCountElement.textContent = count;
    }
}

function clearFilters() {
    // Reset all form fields to 'off' or default values
    document.getElementById('option_type').value = 'both';
    document.getElementById('min_pop').value = 'off';
    document.getElementById('max_pop').value = 'off';
    document.getElementById('min_ror').value = '3';
    document.getElementById('max_ror').value = 'off';
    document.getElementById('min_ev').value = 'off';
    document.getElementById('min_score').value = 'off';
    document.getElementById('auto_fetch_interval').value = 'off';
    document.getElementById('research-form').submit();
}

function updateButtonState(button, isProcessing) {
    if (isProcessing) {
        button.disabled = true;
        button.textContent = 'Processing...';
    } else {
        button.disabled = false;
        button.textContent = button.dataset.originalText || 'Add All Results to Watchlist';
    }
}

function updateTimer() {
    let timeDiffElement = document.getElementById('time-diff');
    if (timeDiffElement) {
        let timeDiff = timeDiffElement.textContent;
        //console.log('Raw time diff:', timeDiff);

        // Parse the time difference
        let match = timeDiff.match(/(?:(\d+) days?,\s*)?(\d+):(\d+):(\d+)/);
        if (match) {
            let [_, days, hours, minutes, seconds] = match.map(x => x ? parseInt(x) : 0);
            //console.log(`Parsed time: ${days} days, ${hours}:${minutes}:${seconds}`);

            let totalSeconds = (days * 24 * 3600) + (hours * 3600) + (minutes * 60) + seconds;
            //console.log('Total seconds:', totalSeconds);

            if (totalSeconds > 0) {
                totalSeconds--;
                days = Math.floor(totalSeconds / (24 * 3600));
                hours = Math.floor((totalSeconds % (24 * 3600)) / 3600);
                minutes = Math.floor((totalSeconds % 3600) / 60);
                seconds = totalSeconds % 60;

                let newTimeDiff = days > 0 
                    ? `${days} days, ${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`
                    : `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
                
                timeDiffElement.textContent = newTimeDiff;
            }
        } else {
            console.log('Failed to parse time difference');
        }
    } else {
        console.log('Time difference element not found');
    }
}



function updateResetTimer() {
    let resetTimerElement = document.getElementById('reset-timer');
    if (resetTimerElement) {
        let now = new Date();
        let resetTime = new Date(now);
        resetTime.setHours(9, 30, 0, 0); // Set to 9:30 AM EST

        if (now > resetTime) {
            resetTime.setDate(resetTime.getDate() + 1);
        }

        let timeDiff = resetTime - now;
        let hours = Math.floor(timeDiff / (1000 * 60 * 60));
        let minutes = Math.floor((timeDiff % (1000 * 60 * 60)) / (1000 * 60));
        let seconds = Math.floor((timeDiff % (1000 * 60)) / 1000);

        resetTimerElement.textContent = 
            `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
    }
}

function updateTimers() {
    updateTimer();
    updateResetTimer();
    updateMarketStatusAndTime();
}


function initMarketInfo() {
    console.log('Initializing market info');
    if (window.timerInterval) {
        clearInterval(window.timerInterval);
    }
    updateTimers(); // Update immediately when initialized
    window.timerInterval = setInterval(() => {
        updateTimers();
    }, 1000);
    console.log("Market info initialized, timer started");
}


function updateMarketStatusAndTime() {
    const marketStatusTimeElement = document.getElementById('market-status-time');
    const marketStatusElement = document.getElementById('market-status');
    const timeDiffElement = document.getElementById('time-diff');

    // Log current time in EST
    const now = new Date();
    const estTime = new Date(now.toLocaleString('en-US', { timeZone: 'America/New_York' }));
    console.log('Current time (EST):', estTime.toLocaleString());

    if (marketStatusTimeElement && marketStatusElement && timeDiffElement) {
        const status = marketStatusElement.textContent.toUpperCase();
        const time = timeDiffElement.textContent;

        console.log('Market status:', status);
        console.log('Time until market change:', time);

        marketStatusTimeElement.style.color = status === 'OPEN' ? '#4CAF50' : '#f44336';
        marketStatusTimeElement.innerHTML = `${status} until: ${time}`;
    } else {
        console.log('One or more required elements not found');
    }
}
