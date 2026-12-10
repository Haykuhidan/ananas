# Chart Builder: Streamlit in Snowflake (draft v0.1)

A self-service app where users load data and build interactive charts without writing code.

## What it does

**Data sources**
- CSV upload: delimiter auto-detected (or pick `,` `;` tab `|`), with a choice of encodings
- JSON upload: arrays of records, nested objects (flattened to `a.b.c` columns), `{"data": [...]}` wrappers (the user picks the key), or NDJSON
- Snowflake table/view: browse Database → Schema → Table (uses the viewer's role), with a row limit
- SQL query: SELECT/WITH only, with a row limit
- Sample data: for demos and trying the app

**Charts:** Bar, Horizontal bar, Line, Area, Scatter, Pie, Donut, Histogram, Box, Heatmap, Treemap

**Controls:** column mapping, aggregation (sum/mean/median/min/max/count), split by color,
multiple measures, sorting, top N, filters on any column (sliders, date ranges, value pickers),
and style options (title, palette, theme, height, labels, legend, log scale, axis titles)

**Export:** interactive chart (HTML), filtered data (CSV), chart settings (JSON)

## Deploy

### Option A: Snowsight UI (quickest)
1. Snowsight → **Projects → Streamlit → + Streamlit App**
2. Pick a database/schema and warehouse, then create the app
3. Replace the code with `streamlit_app.py`
4. **Packages** → add `plotly` (pandas and numpy are already there), or upload `environment.yml`
5. Run, then **Share** with the roles that should use it

### Option B: SQL + stage
```sql
CREATE STAGE IF NOT EXISTS APPS.CHARTS.APP_STAGE;
-- from SnowSQL / Snowflake CLI:
-- PUT file://streamlit_app.py @APPS.CHARTS.APP_STAGE/chart_builder AUTO_COMPRESS=FALSE OVERWRITE=TRUE;
-- PUT file://environment.yml  @APPS.CHARTS.APP_STAGE/chart_builder AUTO_COMPRESS=FALSE OVERWRITE=TRUE;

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

## Notes and limits
- In the warehouse runtime, a Streamlit app runs with the **owner's role** (owner's rights).
  Users can browse whatever that role can see. Give the app a dedicated role with read access
  only to the data you want to expose.
- Uploaded files stay in memory for the session and are never written to Snowflake.
- `use_container_width` is used for compatibility with older Streamlit versions in Snowflake.
  On newer versions it gives a deprecation warning but still works.

## Ideas for v0.2
- Save and load charts (configs in a Snowflake table), with a "My charts" gallery
- Dashboards: several charts on one page
- Push aggregation down to Snowflake (Snowpark `group_by`) for large tables
- Write uploaded files to a Snowflake table
- More chart types: combo (bar + line, dual axis), funnel, waterfall, maps, KPI cards
- Calculated columns and date grouping (day/week/month/quarter)
- PNG export
