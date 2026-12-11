import { useState, useEffect } from 'react'
import './App.css'
import { generatePortfolio as requestPortfolio, getHistory, getSettings, saveSettings } from './api'

// Upper bound for the stable and volatile counts. Keep in step with
// PORTFOLIO_COUNT_MAX in constants.py, which the API enforces.
const COUNT_MAX = 50

// Counts shown until the stored settings load (and kept if that load fails).
// Keep in step with DEFAULT_STABLE_COUNT / DEFAULT_VOLATILE_COUNT in constants.py.
const DEFAULT_STABLE_COUNT = 3
const DEFAULT_VOLATILE_COUNT = 6

// Keep in step with DEFAULT_LLM_MODEL in constants.py.
const DEFAULT_LLM_MODEL = 'nvidia/nemotron-3.5-super-vl:free'

// Comma-separated tickers from a text field; the API normalizes and checks them.
function symbolList(text) {
  return text.split(',').map((symbol) => symbol.trim()).filter(Boolean)
}

function coinNames(coins) {
  return coins.map((coin) => coin.replace('USDT', '')).join(', ') || 'none'
}

// Model and replaced picks of an LLM run; `withReasons` adds each coin's reason
// where there are no pick cards to carry it.
function SelectionSummary({ selection, withReasons }) {
  return (
    <div className="selection-summary">
      <p>
        Picked by {selection.model} ({selection.provider}), shortlist of {selection.shortlist_size},
        attempts: {selection.attempts}.
      </p>
      <p>
        Quant picks replaced: {coinNames(selection.replaced)}. Added instead:{' '}
        {coinNames(selection.added)}.
      </p>
      {withReasons && (
        <ul>
          {Object.entries(selection.reasons).map(([coin, reason]) => (
            <li key={coin}>
              <strong>{coin.replace('USDT', '')}</strong>: {reason}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

// Parse a count input and keep it inside the range the API accepts.
function clampCount(value) {
  const parsed = parseInt(value, 10)
  if (Number.isNaN(parsed)) return 1
  return Math.min(COUNT_MAX, Math.max(1, parsed))
}

// Theme cap: 0 turns it off
function clampThemeCap(value) {
  const parsed = parseInt(value, 10)
  if (Number.isNaN(parsed)) return 0
  return Math.min(COUNT_MAX, Math.max(0, parsed))
}

// Two decimals for magnitudes of 1 or more; below that, 4 significant digits so
// sub-cent coins (SHIB, PEPE) and their MACD values do not round to 0.
// Mirrors formatting.format_number on the CLI side.
function formatNumber(value) {
  if (!Number.isFinite(value) || value === 0 || Math.abs(value) >= 1) {
    return value.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  }
  return value.toLocaleString(undefined, {
    minimumSignificantDigits: 4,
    maximumSignificantDigits: 4,
  })
}

function newestFirst(records) {
  return [...records].sort((a, b) => b.timestamp - a.timestamp)
}

// Score points with an explicit sign, for the breakdown and sentiment rows.
function formatSigned(value) {
  return `${value >= 0 ? '+' : ''}${value.toFixed(2)}`
}

// Fractional change (0.012) as a signed percentage (+1.20%).
function formatPercent(change) {
  return `${change >= 0 ? '+' : ''}${(change * 100).toFixed(2)}%`
}

function averageChange(performance) {
  const values = Object.values(performance)
  if (values.length === 0) return 0
  return values.reduce((sum, value) => sum + value, 0) / values.length
}

// One line comparing an evaluated portfolio's average with holding BTC over the
// same interval. Older records have no saved return, so it is recomputed from
// the per-coin changes; a missing BTC price shows as unavailable, never as -100%.
function BtcComparison({ evaluation }) {
  const performance = evaluation.performance || {}
  if (Object.keys(performance).length === 0) return null
  const average = Number.isFinite(evaluation.portfolio_return)
    ? evaluation.portfolio_return
    : averageChange(performance)
  const btc = evaluation.btc_return
  const tone = (value) => `gain-indicator ${value >= 0 ? 'up' : 'down'}`
  return (
    <div className="btc-comparison">
      <span>
        Portfolio <span className={tone(average)}>{formatPercent(average)}</span>
      </span>
      {Number.isFinite(btc) ? (
        <>
          <span>
            BTC <span className={tone(btc)}>{formatPercent(btc)}</span>
          </span>
          <span>
            {average > btc ? 'Beat' : 'Trailed'} BTC by{' '}
            <span className={tone(average - btc)}>
              {(Math.abs(average - btc) * 100).toFixed(2)} pts
            </span>
          </span>
        </>
      ) : (
        <span className="muted">BTC: price unavailable</span>
      )}
    </div>
  )
}

// Components that add up to a pick's score, in the order the pipeline applies them.
const BREAKDOWN_ROWS = [
  ['Base', 'base'],
  ['History', 'history_adjustment'],
  ['News', 'news_adjustment'],
  ['RSI', 'rsi_adjustment'],
  ['MACD', 'macd_adjustment'],
]

function ScoreBreakdown({ explanation }) {
  return (
    <dl className="score-breakdown">
      {BREAKDOWN_ROWS.map(([label, key]) => {
        const value = explanation[key]
        if (!Number.isFinite(value)) return null
        // Colour by the shown (rounded) value, so "+0.00" stays neutral
        const shown = Math.round(value * 100)
        const tone = key === 'base' || shown === 0 ? '' : shown > 0 ? 'up' : 'down'
        return (
          <div key={key} className="breakdown-row">
            <dt>{label}</dt>
            <dd className={tone}>
              {key === 'base' ? value.toFixed(2) : formatSigned(value)}
            </dd>
          </div>
        )
      })}
    </dl>
  )
}

// Shown after a run that evaluated past portfolios: one row per portfolio with
// its average change, the comparison with BTC and the per-coin changes.
function EvaluationSummary({ results, held }) {
  return (
    <section className="glass-panel" aria-label="Just evaluated">
      <div className="panel-content">
        <h2 className="panel-title">
          Just Evaluated
          <span className="panel-subtitle">
            {results.length} past portfolio{results.length === 1 ? '' : 's'}
            {held > 0 && ` · ${held} too recent, left for a later run`}
          </span>
        </h2>
        <div className="history-list">
          {results.map((result) => {
            const average = averageChange(result.performance)
            return (
              <div key={result.timestamp} className="history-card">
                <div className="history-header">
                  <span>Portfolio from {new Date(result.timestamp * 1000).toLocaleString()}</span>
                  <span className={`gain-indicator ${average >= 0 ? 'up' : 'down'}`}>
                    Avg {formatPercent(average)}
                  </span>
                </div>
                <BtcComparison evaluation={result} />
                <div className="history-picks">
                  {Object.entries(result.performance).map(([coin, change]) => (
                    <div key={coin} className="pick-pill">
                      <span>{coin.replace('USDT', '')}</span>
                      <span className={`gain-indicator ${change >= 0 ? 'up' : 'down'}`}>
                        {formatPercent(change)}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )
          })}
        </div>
      </div>
    </section>
  )
}

function App() {
  const [loading, setLoading] = useState(false)
  const [portfolio, setPortfolio] = useState([])
  const [news, setNews] = useState([])
  const [impacts, setImpacts] = useState([])
  // Past portfolios the last run evaluated, and how many it left pending
  const [evaluation, setEvaluation] = useState({ results: [], held: 0 })
  // Non-fatal load failures (settings, history): shown, but the page still works
  const [warnings, setWarnings] = useState([])
  const [history, setHistory] = useState([])
  const [stableCount, setStableCount] = useState(DEFAULT_STABLE_COUNT)
  const [volatileCount, setVolatileCount] = useState(DEFAULT_VOLATILE_COUNT)
  // Constraints (saved with the counts): comma-separated tickers, theme cap (0 = off)
  const [excludeText, setExcludeText] = useState('')
  const [includeText, setIncludeText] = useState('')
  const [maxPerTheme, setMaxPerTheme] = useState(0)
  // Hold winners (#22): keep the last portfolio's gainers, replace only the rest
  const [holdWinners, setHoldWinners] = useState(false)
  const [selectionMode, setSelectionMode] = useState('quant')
  const [llmModel, setLlmModel] = useState(DEFAULT_LLM_MODEL)
  // LLM metadata of the cards on screen (null for quant runs)
  const [selection, setSelection] = useState(null)
  const [error, setError] = useState(null)
  const [isMock, setIsMock] = useState(false)
  // Where the cards on screen came from: { saved: true } = latest history record
  const [portfolioInfo, setPortfolioInfo] = useState(null)
  // True until the first settings/history load settles. Controls stay disabled
  // meanwhile, so a late load cannot overwrite a run the user already started
  // and a run cannot save default counts over the stored settings.
  const [initializing, setInitializing] = useState(true)

  // Trigger portfolio generation. Only runs when the user asks for it: each run
  // evaluates pending records and appends a new one to history.
  const generatePortfolio = async () => {
    setLoading(true)
    setError(null)
    setWarnings([])
    try {
      // 1. Save the counts and constraints. This is a partial update: settings the
      // dashboard does not show (variance_percentile) keep their stored value.
      const saved = await saveSettings({
        stable_count: stableCount,
        volatile_count: volatileCount,
        exclude_symbols: symbolList(excludeText),
        include_symbols: symbolList(includeText),
        max_per_theme: maxPerTheme,
        hold_winners: holdWinners,
      })
      showConstraints(saved)

      // 2. Fetch the recommendations
      const data = await requestPortfolio(stableCount, volatileCount, {
        selectionMode,
        llmModel: llmModel.trim(),
      })
      setPortfolio(data.portfolio || [])
      setSelection(data.selection || null)
      setIsMock(Boolean(data.mock))
      setPortfolioInfo({ saved: false, time: Date.now() })
      setNews(data.news || [])
      setImpacts(data.sentiment_impacts || [])
      setEvaluation({ results: data.evaluation_results || [], held: data.held_evaluations || 0 })
      try {
        setHistory(newestFirst(await getHistory()))
      } catch (err) {
        setWarnings([`Could not refresh history: ${err.message}`])
      }
    } catch (err) {
      setError(err.message)
    } finally {
      setLoading(false)
    }
  }

  // Show the stored (normalized) constraints in the inputs
  const showConstraints = (settings) => {
    setExcludeText((settings.exclude_symbols || []).join(', '))
    setIncludeText((settings.include_symbols || []).join(', '))
    setMaxPerTheme(settings.max_per_theme || 0)
    setHoldWinners(Boolean(settings.hold_winners))
  }

  // On load, read settings and history only. The latest saved portfolio is shown
  // from history; nothing is generated until the button is pressed.
  useEffect(() => {
    let cancelled = false
    const init = async () => {
      const failures = []
      const [settings, records] = await Promise.all([
        getSettings().catch((err) => {
          failures.push(`Could not load saved settings, using defaults: ${err.message}`)
          return null
        }),
        getHistory().catch((err) => {
          failures.push(`Could not load history: ${err.message}`)
          return []
        }),
      ])
      if (cancelled) return
      setInitializing(false)
      setWarnings(failures)
      if (settings) {
        setStableCount(settings.stable_count)
        setVolatileCount(settings.volatile_count)
        showConstraints(settings)
      }
      const sorted = newestFirst(records)
      setHistory(sorted)
      const latest = sorted[0]
      if (latest?.picks?.length) {
        setPortfolio(latest.picks)
        setSelection(latest.selection || null)
        setIsMock(false)
        setPortfolioInfo({ saved: true, time: latest.timestamp * 1000 })
      }
    }
    init()
    return () => {
      cancelled = true
    }
  }, [])

  return (
    <div className="app-container">
      {/* Header */}
      <header className="app-header">
        <div className="brand-section">
          <h1 className="brand-title">Daily Coin</h1>
          <p className="brand-subtitle">Heuristic Multi-Factor Cryptocurrency Portfolio Generator</p>
        </div>
        
        <div className="controls-section">
          <div className="settings-group">
            <label htmlFor="stable-input">Stable:</label>
            <input 
              id="stable-input"
              type="number" 
              min="1" 
              max={COUNT_MAX}
              value={stableCount}
              onChange={(e) => setStableCount(clampCount(e.target.value))}
              disabled={initializing}
              className="settings-input"
            />
            <label htmlFor="volatile-input">Volatile:</label>
            <input 
              id="volatile-input"
              type="number" 
              min="1" 
              max={COUNT_MAX}
              value={volatileCount}
              onChange={(e) => setVolatileCount(clampCount(e.target.value))}
              disabled={initializing}
              className="settings-input"
            />
            <label htmlFor="mode-input">Selection:</label>
            <select
              id="mode-input"
              value={selectionMode}
              onChange={(e) => setSelectionMode(e.target.value)}
              disabled={initializing}
              className="settings-input mode-input"
            >
              <option value="quant">Quant</option>
              <option value="llm">LLM (OpenRouter)</option>
            </select>
            {selectionMode === 'llm' && (
              <>
                <label htmlFor="model-input">Model:</label>
                <input
                  id="model-input"
                  type="text"
                  maxLength={120}
                  value={llmModel}
                  placeholder={DEFAULT_LLM_MODEL}
                  onChange={(e) => setLlmModel(e.target.value)}
                  className="settings-input model-input"
                />
              </>
            )}
          </div>
          <div className="settings-group">
            <label htmlFor="exclude-input">Never pick:</label>
            <input
              id="exclude-input"
              type="text"
              value={excludeText}
              placeholder="e.g. DOGE, PEPE"
              onChange={(e) => setExcludeText(e.target.value)}
              disabled={initializing}
              className="settings-input symbols-input"
            />
            <label htmlFor="include-input">Always pick:</label>
            <input
              id="include-input"
              type="text"
              value={includeText}
              placeholder="e.g. BTC"
              onChange={(e) => setIncludeText(e.target.value)}
              disabled={initializing}
              className="settings-input symbols-input"
            />
            <label htmlFor="theme-cap-input" title="Most picks of one theme (e.g. Meme) per bucket; 0 = no cap">
              Max per theme:
            </label>
            <input
              id="theme-cap-input"
              type="number"
              min="0"
              max={COUNT_MAX}
              value={maxPerTheme}
              onChange={(e) => setMaxPerTheme(clampThemeCap(e.target.value))}
              disabled={initializing}
              className="settings-input"
            />
            <label
              htmlFor="hold-winners-input"
              title="Keep the last portfolio's coins that gained and replace only the rest"
            >
              Hold winners:
            </label>
            <input
              id="hold-winners-input"
              type="checkbox"
              checked={holdWinners}
              onChange={(e) => setHoldWinners(e.target.checked)}
              disabled={initializing}
            />
          </div>
          <button 
            onClick={generatePortfolio} 
            disabled={loading || initializing}
            className="btn-primary"
          >
            {loading ? 'Rebalancing...' : initializing ? 'Loading...' : 'Run Portfolio Generator'}
          </button>
        </div>
      </header>

      {error && (
        <div className="error-notice" role="alert">
          Error: {error}
        </div>
      )}

      {warnings.map((warning) => (
        <div key={warning} className="warning-notice" role="status">
          {warning}
        </div>
      ))}

      {/* Tied to the cards on screen, so it stays up if a later request fails */}
      {isMock && portfolio.length > 0 && (
        <div className="mock-notice" role="status">
          Binance is unavailable: these picks use mock market data. They are placeholders,
          were not saved to history, and past picks were not evaluated.
        </div>
      )}

      {/* Main Grid */}
      <div className="dashboard-grid">
        {/* Left Side: Current Recommendations */}
        <div className="dashboard-column">
          <section className="glass-panel">
            <div className="panel-content">
              <h2 className="panel-title">
                Recommended Allocation
                {portfolio.length > 0 && (
                  <span className="panel-subtitle">
                    {portfolio.filter(p => p.type === 'Stable').length} Stable / {portfolio.filter(p => p.type === 'Volatile').length} Volatile
                    {portfolioInfo && (
                      <>
                        {' · '}
                        {portfolioInfo.saved ? 'Last saved run, entry prices from ' : 'Generated '}
                        {new Date(portfolioInfo.time).toLocaleString()}
                      </>
                    )}
                  </span>
                )}
              </h2>
              
              {!loading && selection && <SelectionSummary selection={selection} />}

              {loading ? (
                <div className="loading-spinner">
                  <div className="spinner"></div>
                  <p>Fetching market data, executing technical analysis & evaluating sentiment...</p>
                </div>
              ) : portfolio.length === 0 ? (
                <div className="empty-state">
                  No saved portfolio yet. Click "Run Portfolio Generator" above to create one.
                </div>
              ) : (
                <div className="portfolio-grid">
                  {portfolio.map((coin) => (
                    <div key={coin.coin} className="coin-card">
                      <div className="coin-card-header">
                        <span className="coin-symbol">{coin.display_name}</span>
                        <span className="coin-badges">
                          {coin.held_return != null && (
                            <span className="coin-theme" title="Kept from the last portfolio">
                              Held {formatPercent(coin.held_return)}
                            </span>
                          )}
                          {coin.theme && <span className="coin-theme">{coin.theme}</span>}
                          <span className={`coin-badge ${coin.type.toLowerCase()}`}>
                            {coin.type}
                          </span>
                        </span>
                      </div>
                      <div className="coin-price">
                        ${formatNumber(coin.price)}
                      </div>
                      <div className="coin-metrics">
                        <div className="metric-item">
                          <span className="metric-label">Score</span>
                          <span className="metric-value highlight">{coin.score.toFixed(2)}</span>
                        </div>
                        <div className="metric-item">
                          <span className="metric-label">RSI (14)</span>
                          <span className="metric-value">{coin.rsi.toFixed(1)}</span>
                        </div>
                        {coin.explanation && (
                          <div className="metric-item">
                            <span className="metric-label">MACD</span>
                            <span className="metric-value">
                              {formatNumber(coin.explanation.macd)} / {formatNumber(coin.explanation.signal)}
                            </span>
                          </div>
                        )}
                      </div>
                      {coin.reason && <p className="coin-explanation">{coin.reason}</p>}
                      {coin.explanation && <ScoreBreakdown explanation={coin.explanation} />}
                      {coin.explanation?.summary && (
                        <p className="coin-explanation">{coin.explanation.summary}</p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </section>

          {!loading && evaluation.results.length > 0 && (
            <EvaluationSummary results={evaluation.results} held={evaluation.held} />
          )}

          {/* Past Performance / Logs */}
          <section className="glass-panel">
            <div className="panel-content">
              <h2 className="panel-title">Historical Portfolios & Evaluation</h2>
              <div className="history-list">
                {history.length === 0 ? (
                  <div className="empty-state">No past evaluations recorded yet.</div>
                ) : (
                  history.map((record, index) => {
                    const date = new Date(record.timestamp * 1000).toLocaleString()
                    return (
                      <div key={index} className="history-card">
                        <div className="history-header">
                          <span>Portfolio Generated at {date}</span>
                          <span className="history-status">
                            {record.evaluated ? 'Evaluated' : 'Pending Evaluation'}
                          </span>
                        </div>
                        {record.evaluated && <BtcComparison evaluation={record} />}
                        {record.selection && (
                          <SelectionSummary selection={record.selection} withReasons />
                        )}
                        <div className="history-picks">
                          {record.portfolio.map((coin) => {
                            const performance = record.performance?.[coin]
                            return (
                              <div key={coin} className="pick-pill">
                                <span>{coin.replace('USDT', '')}</span>
                                {performance !== undefined && (
                                  <span className={`gain-indicator ${performance >= 0 ? 'up' : 'down'}`}>
                                    {performance >= 0 ? '+' : ''}{(performance * 100).toFixed(2)}%
                                  </span>
                                )}
                              </div>
                            )
                          })}
                        </div>
                      </div>
                    )
                  })
                )}
              </div>
            </div>
          </section>
        </div>

        {/* Right Side: News Sentiment Hub */}
        <section className="glass-panel">
          <div className="panel-content">
            <h2 className="panel-title">Crypto News & VADER Sentiment</h2>
            {impacts.length > 0 && (
              <div className="impact-list" aria-label="Sentiment impacts">
                <h3 className="impact-heading">Score impact this run</h3>
                {impacts.map((impact) => (
                  <div key={impact.coin} className="impact-item">
                    <div className="impact-row">
                      <span className="coin-symbol">{impact.coin.replace('USDT', '')}</span>
                      <span className={`news-badge ${impact.sentiment === 'Bullish' ? 'positive' : 'negative'}`}>
                        {impact.sentiment}
                      </span>
                      <span className={`impact-adjustment ${impact.adjustment >= 0 ? 'up' : 'down'}`}>
                        {formatSigned(impact.adjustment)} score
                      </span>
                    </div>
                    <p className="impact-headline">{impact.headline}</p>
                  </div>
                ))}
              </div>
            )}
            <div className="news-list">
              {news.length === 0 ? (
                <div className="empty-state">No news parsed yet. Click "Run Portfolio Generator" to pull the RSS feed.</div>
              ) : (
                news.map((item, index) => (
                  <div key={index} className="news-item">
                    <a href={item.link} target="_blank" rel="noopener noreferrer" className="news-title">
                      {item.title}
                    </a>
                    <div className="news-meta">
                      <span>Source: {item.source}</span>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </section>
      </div>
    </div>
  )
}

export default App
