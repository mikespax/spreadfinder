// covered_calls.js

const MAX_TICKERS = 20;

document.addEventListener('DOMContentLoaded', function() {
    const form = document.getElementById('covered-calls-form');
    const tickersInput = document.getElementById('tickers');
    const warningDiv = document.createElement('div');
    warningDiv.style.color = 'red';
    warningDiv.style.marginTop = '5px';
    tickersInput.parentNode.appendChild(warningDiv);

    // Set margin rate checkbox to unchecked by default
    const marginRateCheckbox = document.getElementById('use_margin_rate');
    marginRateCheckbox.checked = false;

    form.addEventListener('submit', function(e) {
        e.preventDefault(); // Always prevent default form submission
        const tickers = tickersInput.value.split(',').map(ticker => ticker.trim()).filter(ticker => ticker.length > 0);
        
        if (tickers.length > MAX_TICKERS) {
            warningDiv.textContent = `Error: Maximum ${MAX_TICKERS} tickers allowed. Please remove ${tickers.length - MAX_TICKERS} ticker(s).`;
            return;
        }

        const formData = new FormData(this);
        const jsonData = Object.fromEntries(formData.entries());
        jsonData.tickers = tickers;
        jsonData.use_margin_rate = formData.get('use_margin_rate') === 'on';

        document.getElementById('loading').style.display = 'block';
        document.getElementById('results').innerHTML = '';

        fetch('/covered_calls', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(jsonData)
        })
        .then(response => {
            if (!response.ok) {
                throw new Error(`HTTP error! status: ${response.status}`);
            }
            return response.json();
        })
        .then(data => {
            document.getElementById('loading').style.display = 'none';
            displayResults(data.opportunities, data.total_trades, data.filtered_reasons, data.error_tickers, jsonData.use_margin_rate);
        })
        .catch((error) => {
            document.getElementById('loading').style.display = 'none';
            console.error('Error:', error);
            showMessage(`Error: ${error.message}`, 'error');
        });
    });

    // Add real-time validation
    tickersInput.addEventListener('input', function() {
        const tickers = this.value.split(',').map(ticker => ticker.trim()).filter(ticker => ticker.length > 0);
        if (tickers.length > MAX_TICKERS) {
            warningDiv.textContent = `Error: Maximum ${MAX_TICKERS} tickers allowed. Please remove ${tickers.length - MAX_TICKERS} ticker(s).`;
        } else {
            warningDiv.textContent = '';
        }
    });

    // Add event listeners for the new buttons
    document.getElementById('this-week').addEventListener('click', () => populateTickers('this_week'));
    document.getElementById('next-week').addEventListener('click', () => populateTickers('next_week'));
});

function populateTickers(period) {
    fetch(`/covered_calls/fetch_earnings_tickers?period=${period}`)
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
                showMessage(`Added ${addedCount} tickers with upcoming earnings`, 'success');
            }
        })
        .catch(error => {
            console.error('Error fetching tickers:', error);
            showMessage(`Error fetching tickers: ${error.message}`, 'error');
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
        default:
            messageDiv.style.backgroundColor = '#333';
            messageDiv.style.color = 'white';
    }

    messageDiv.style.display = 'block';

    setTimeout(() => {
        messageDiv.style.display = 'none';
    }, 3000);
}

function updateTokenEstimate() {
    const tickers = document.getElementById('tickers').value.split(/[,\s]+/).filter(t => t.trim() !== '');
    const tokenEstimate = tickers.length * 3;
    document.getElementById('token-estimate').textContent = tokenEstimate;
}

function displayResults(opportunities, totalTrades, filteredReasonsSummary, errorTickers, useMarginRate) {
    const resultsDiv = document.getElementById('results');
    resultsDiv.innerHTML = `<h2>Results (${opportunities.length} opportunities out of ${totalTrades} trades considered)</h2>`;

    if (errorTickers && errorTickers.length > 0) {
        resultsDiv.innerHTML += '<h3>Tickers with Errors:</h3>';
        const errorList = document.createElement('ul');
        errorTickers.forEach(error => {
            const ticker = error.split(':')[0].trim();
            errorList.innerHTML += `<li>${ticker} was invalid and no results were found.</li>`;
        });
        resultsDiv.appendChild(errorList);
    }

    if (opportunities.length === 0) {
        resultsDiv.innerHTML += '<p>No opportunities found matching the criteria.</p>';
        return;
    }

    if (Object.keys(filteredReasonsSummary).length > 0) {
        resultsDiv.innerHTML += '<h3>Filtered Results Summary:</h3>';
        const reasonsList = document.createElement('ul');
        for (const [reason, count] of Object.entries(filteredReasonsSummary)) {
            let readableReason = reason;
            switch (reason) {
                case "Did not meet ROR, POP, or EV criteria":
                    readableReason = "did not meet the minimum criteria for Return on Risk, Probability of Profit, or Expected Value";
                    break;
                case "Negative or zero max profit":
                    readableReason = "had zero or negative maximum profit";
                    break;
            }
            reasonsList.innerHTML += `<li>${count} trade${count !== 1 ? 's were' : ' was'} filtered out because they ${readableReason.toLowerCase()}.</li>`;
        }
        resultsDiv.appendChild(reasonsList);
    }

    const table = document.createElement('table');
    table.className = 'results-table';
    let tableHeaders = `
        <thead>
            <tr>
                <th class="sortable" data-sort="ticker">Ticker</th>
                <th class="sortable" data-sort="stock_price">Stock</th>
                <th class="sortable" data-sort="short_strike">Strike</th>
                <th>ER</th>
                <th class="sortable" data-sort="premium">Credit</th>
                <th class="sortable" data-sort="max_profit">Profit</th>
                <th class="sortable" data-sort="ror">ROR</th>
                <th class="sortable" data-sort="pop">POP</th>
                <th class="sortable" data-sort="ev">EV</th>
                <th class="sortable" data-sort="atm_iv">IV</th>
                <th>MaxPain</th>
                <th>MCap</th>
    `;
    if (useMarginRate) {
        tableHeaders += `
                <th>Margin Int</th>
                <th>Excl Profit</th>
        `;
    }
    tableHeaders += `
            </tr>
        </thead>
    `;
    table.innerHTML = tableHeaders + '<tbody></tbody>';

    opportunities.sort((a, b) => b.ev - a.ev);

    populateTableBody(opportunities, table, useMarginRate);
    resultsDiv.appendChild(table);

    document.querySelectorAll('.sortable').forEach(headerCell => {
        headerCell.addEventListener('click', () => {
            const sortBy = headerCell.getAttribute('data-sort');
            sortTable(sortBy, opportunities, table, useMarginRate);
        });
    });
}

function populateTableBody(opportunities, table, useMarginRate) {
    const tbody = table.querySelector('tbody');
    tbody.innerHTML = '';

    opportunities.forEach(opp => {
        const row = tbody.insertRow();
        let rowHTML = `
            <td>${opp.ticker}</td>
            <td>$${opp.stock_price.toFixed(2)}</td>
            <td>$${opp.short_strike.toFixed(2)}</td>
            <td>${formatERInfo(opp.er_info)}</td>
            <td>$${opp.premium.toFixed(2)}</td>
            <td>$${opp.max_profit.toFixed(2)}</td>
            <td>${opp.ror.toFixed(1)}%</td>
            <td>${opp.pop.toFixed(1)}%</td>
            <td>$${opp.ev.toFixed(2)}</td>
            <td>${opp.atm_iv.toFixed(0)}%</td>
            <td>${opp.max_pain_strike ? '$' + opp.max_pain_strike.toFixed(0) : 'N/A'}</td>
            <td>${formatMarketCap(opp.market_cap)}</td>
        `;
        if (useMarginRate) {
            rowHTML += `
                <td>$${opp.margin_interest.toFixed(2)}</td>
                <td>$${opp.excluded_profit.toFixed(2)}</td>
            `;
        }
        row.innerHTML = rowHTML;
    });
}

function sortTable(sortBy, opportunities, table, useMarginRate) {
    const multiplier = sortBy === 'ticker' ? 1 : -1;

    opportunities.sort((a, b) => {
        if (a[sortBy] < b[sortBy]) return -1 * multiplier;
        if (a[sortBy] > b[sortBy]) return 1 * multiplier;
        return 0;
    });

    populateTableBody(opportunities, table, useMarginRate);
}

function formatERInfo(erInfo) {
    if (erInfo === "No ER data") return "-";
    const parts = erInfo.split(': ')[1].split(' - ');
    return parts[0];
}

function formatMarketCap(marketCap) {
    if (marketCap === null || marketCap === undefined) return 'N/A';
    if (marketCap >= 1e12) return `$${(marketCap / 1e12).toFixed(1)}T`;
    if (marketCap >= 1e9) return `$${(marketCap / 1e9).toFixed(1)}B`;
    if (marketCap >= 1e6) return `$${(marketCap / 1e6).toFixed(1)}M`;
    return `$${marketCap.toFixed(1)}`;
}
