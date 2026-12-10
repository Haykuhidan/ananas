# Chart Builder: Streamlit in Snowflake

A self-service app where users load data and build interactive charts without writing code.

## What it does

**Data sources**
- CSV upload: delimiter auto-detected (or pick `,` `;` tab `|`), with a choice of encodings
- JSON upload: arrays of records, nested objects (flattened to `a.b.c` columns), `{"data": [...]}` wrappers (the user picks the key), or NDJSON
- Snowflake table/view: browse Database → Schema → Table (uses the app's role)
- SQL query: SELECT/WITH only
- Sample data: for demos and trying the app

**Charts:** Bar, Horizontal bar, Line, Area, Scatter, Pie, Donut, Histogram, Box, Heatmap, Treemap

**Controls:** column mapping, aggregation (sum/mean/median/min/max/count), date grouping
(day/week/month/quarter/year), split by color, multiple measures, sorting, top N,
filters on any column, and style options (title, palette, theme, height, labels, legend,
log scale, axis titles)

**Export:** interactive chart (HTML), the chart's data (CSV), chart settings (JSON)

## Large Snowflake tables

For Snowflake tables and SQL queries **no rows are downloaded up front**. The work runs in the warehouse:

| What | Runs in Snowflake as |
|---|---|
| Filters | `WHERE` |
| Bar / line / area / pie / heatmap / treemap | `GROUP BY` + `SUM/AVG/MEDIAN/MIN/MAX/COUNT` |
| Date grouping | `DATE_TRUNC` |
| Top N | a ranking query, then `WHERE key IN (…)` |
| Histogram | binning with `FLOOR` + `GROUP BY` |
| Box plot | `MIN`, `APPROX_PERCENTILE`, `MEDIAN`, `MAX` per group |
| Scatter, box points | `SAMPLE (n ROWS)`, up to 50,000 points |
| Filter controls | `MIN/MAX` and the 1,000 most common values |

Only the chart-ready result comes back, capped at 5,000 groups (a note appears if the cap is hit).
Results are cached by their SQL for 10 minutes. The **Data** tab shows every query the app sent.

Files and sample data are handled in memory with pandas, using the same code path (`PandasBackend`).

## Project layout

```
streamlit_app.py   UI: sources, filters, chart settings
backends.py        PandasBackend + SnowflakeBackend (same interface)
charts.py          builds Plotly figures from backend results
loaders.py         CSV / JSON parsing, sample data, type detection
environment.yml    packages for Streamlit in Snowflake
tests/             backend parity + chart tests (no Snowflake account needed)
```

## Deploy

### Option A: Snowsight UI
1. Snowsight → **Projects → Streamlit → + Streamlit App**. Pick a database/schema and warehouse.
2. Replace the code with `streamlit_app.py`.
3. In the file pane, add `backends.py`, `charts.py` and `loaders.py`.
4. **Packages** → add `plotly`, or upload `environment.yml`.
5. Run, then **Share** with the roles that should use it.

### Option B: SQL + stage
```sql
CREATE STAGE IF NOT EXISTS APPS.CHARTS.APP_STAGE;
-- from SnowSQL / Snowflake CLI, for each of:
--   streamlit_app.py backends.py charts.py loaders.py environment.yml
-- PUT file://<file> @APPS.CHARTS.APP_STAGE/chart_builder AUTO_COMPRESS=FALSE OVERWRITE=TRUE;

CREATE OR REPLACE STREAMLIT APPS.CHARTS.CHART_BUILDER
  ROOT_LOCATION = '@APPS.CHARTS.APP_STAGE/chart_builder'
  MAIN_FILE = 'streamlit_app.py'
  QUERY_WAREHOUSE = <your_warehouse>
  TITLE = 'Chart Builder';

GRANT USAGE ON STREAMLIT APPS.CHARTS.CHART_BUILDER TO ROLE <analyst_role>;
```
Or with the Snowflake CLI: `snow streamlit deploy`.

### Run locally (no Snowflake)
```bash
pip install streamlit plotly pandas
streamlit run streamlit_app.py
```
The Snowflake sources are hidden when no session is available.

## Tests
```bash
pip install -r requirements-dev.txt
pytest
```
The Snowflake backend is tested with Snowpark's local-testing emulator and compared
result-by-result with the pandas backend. Real Snowflake is still worth a manual
check after deploying.

## Notes and limits
- In the warehouse runtime, a Streamlit app runs with the **owner's role** (owner's rights).
  Users can browse whatever that role can see. Give the app a dedicated role with read access
  only to the data you want to expose.
- Uploaded files stay in memory for the session and are never written to Snowflake.
- `use_container_width` is used for compatibility with older Streamlit versions in Snowflake.

## Roadmap
- [x] Push aggregation down to Snowflake for large tables
- [ ] Save and load charts (configs in a Snowflake table), with a "My charts" gallery
- [ ] Dashboards: several charts on one page
- [ ] Write uploaded files to a Snowflake table
- [ ] More chart types: combo (bar + line, dual axis), funnel, waterfall, maps, KPI cards
- [ ] Calculated columns
- [ ] PNG export
