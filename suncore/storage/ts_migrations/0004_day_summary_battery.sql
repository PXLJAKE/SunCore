-- SPDX-License-Identifier: Apache-2.0
-- ADR-0026: what the battery still holds and its wear, per day, for an honest savings figure.
-- Schema 4 of timeseries.db is read by an older version as "no time series" (it refuses a newer
-- file and leaves it untouched): export before updating. The columns are additive.

-- stored_wh: energy in the battery at the end of the day minus at its start (NULL = no charge
-- level or capacity known). stored_price: what a stored kWh is worth, the mean import price of the
-- day's priced slots times the discharge efficiency. wear_cost: calculated wear of the throughput.
ALTER TABLE day_summary ADD COLUMN stored_wh REAL;
ALTER TABLE day_summary ADD COLUMN stored_price REAL;
ALTER TABLE day_summary ADD COLUMN wear_cost REAL;

-- The next nightly run walks the whole stored history once and fills the new columns of the
-- frozen rows; everything else in them stays as it is.
DELETE FROM meta WHERE key = 'day_summary_seeded_at';
