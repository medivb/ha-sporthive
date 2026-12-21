# MYLAPS Sporthive Custom Integration for Home Assistant

Imports MYLAPS Sporthive **practice (training)** results into Home Assistant:

- **Last training** sensors: date, location, sport, laps, distance, best/average/median lap, active and total time, fastest and average speed. They cover the whole training (all its sessions). Best lap and fastest speed include `achieved_at`; the laps sensor carries every lap in its `lap_times` attribute (same fields as the `laps` attribute of *Selected training*, see below).
- **Overall records per sport**: *Overall best lap <sport>* and *Overall fastest speed <sport>* (e.g. `sensor.sporthive_<chip>_overall_best_lap_ice_skating`), added automatically for every sport, with `achieved_at`, location and track length.
- **Profile picture**: an image entity with the picture of your MYLAPS account.
- **Fast laps and flat streaks**: *Last training fast laps* (laps under 70 s), *Last training longest flat streak* and *Overall longest flat streak <sport>* (e.g. `sensor.sporthive_<chip>_overall_longest_flat_streak_ice_skating`). See [Fast laps and flat streaks](#fast-laps-and-flat-streaks).
- **Selected training**: a *Training* select and a *Selected training* sensor with every lap of the chosen training, for lap charts. See [Lap chart with the ApexCharts card](#lap-chart-with-the-apexcharts-card).
- **Per location** sensors (added automatically for each rink or track): personal best lap, fastest speed, total distance and number of activities.
- The full history as **long-term statistics**, for the *Statistics graph* card:
  - per location (lap times are only comparable on the same track): `sporthive:<chip>_loc<location id>_best_lap`, `_average_lap`, `_median_lap`, `_fastest_speed`, `_laps`, `_distance`, `_active_time`, `_fast_laps`, `_flat_streaks`, `_longest_flat_streak`;
  - overall totals across locations: `sporthive:<chip>_laps`, `_distance`, `_active_time`, `_fast_laps`, `_flat_streaks`.
- **Competition results** (optional) from [SpeedskatingResults.com](https://speedskatingresults.com): a personal record per distance, the last competition and all competitions, each result with a link to the full results of that race. See [Competition results](#competition-results-from-speedskatingresultscom).

> Unofficial. The author has no professional relation with MYLAPS or Sporthive. It uses the private API behind sporthive.com (`practice-api.speedhive.com`), which can change without notice. Check the MYLAPS terms of use before relying on it.

## Installation

1. Add via HACS or Marketplace:  
[![HACS Install](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=medivb&repository=ha-sporthive&category=integration)
2. Restart Home Assistant.
3. Add via Integration Setup:  
[![Config Flow Start](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=sporthive)
4. Enter your MYLAPS **email address** and **password**, and the link of any of your activities, e.g. `https://sporthive.com/practice/1234567890/activity`.

## Languages and icon

The setup and options screens are available in English and Dutch. The integration ships its own icon, with a dark-mode variant, in `custom_components/sporthive/brand/` (shown from Home Assistant 2026.3).

## Sign-in

MYLAPS signs in through Azure AD B2C. Its tokens for sporthive.com last 1 hour (access) and 24 hours from sign-in (refresh), and renewing does not extend the 24 hours. The integration therefore:

- renews the 1-hour token with the refresh token (the refresh token is kept across restarts);
- signs in again with your email address and password about once a day, by repeating the steps of the MYLAPS sign-in page.

Consequences:

- Your password is stored in Home Assistant's `.storage/core.config_entries`, unencrypted. Use a password unique to MYLAPS and protect your Home Assistant backups.
- If MYLAPS changes its sign-in page, adds a captcha or MFA, or asks you to accept new terms, the automatic sign-in fails. The log then says so; sign in once on sporthive.com and reload the integration. A wrong password opens a *Re-authenticate* prompt.

## How the history is found

The integration reads your account's activity list (all activities on the first run, the newest 10 afterwards) and fetches each new activity with all its sessions and laps: up to 10 activities every 2 minutes until the history is complete, then a check every 3 hours. The *Activities imported* sensor shows progress (`pending_backfill`) and the number of activities on your account (`activities_on_account`).

Each activity becomes one hourly statistic row in the hour it started. Distance is laps × track length.

## Fast laps and flat streaks

Every lap of every training is stored, with its session, start and end time, lap time, speed and MYLAPS status.

- A **fast lap** is a lap quicker than the fast-lap limit (default 70 s).
- A **flat streak** is a run of consecutive fast laps in one session in which the slowest and the fastest lap differ by at most the margin (default 10 s), with at least the minimum number of laps (default 3). The whole run must fit within the margin, so a slow drift (for example from 45 s to 60 s) does not count as flat. A lap at or above the fast-lap limit, or a new session, ends the streak. The first lap of a session counts like any other lap.
- Streaks do not overlap: the longest streak is taken first, then the longest one in the remaining laps, and so on.

Per training this gives the number of fast laps, the number of flat streaks and the longest flat streak (in laps, with its duration and start time). These figures are also stored as long-term statistics, so the *Statistics graph* card shows your progress over weeks and months.

The fast-lap limit, the margin and the minimum number of laps can be changed under *Configure* (see below). After saving, all figures and statistics are recalculated from the stored laps.

When you upgrade from a version before 1.1, the integration fetches every training once more to get its laps, at the usual pace of 10 trainings every 2 minutes. The flat-streak figures of older trainings appear as their laps arrive.

## Lap chart with the ApexCharts card

The *Training* select (`select.sporthive_<chip>_training`) chooses which training the *Selected training* sensor (`sensor.sporthive_<chip>_selected_training`) shows. *Latest training* follows the newest training automatically. The sensor's state is the start of the training; its attributes include:

- `laps`: every lap with `index` (1, 2, …), `session`, `lap` (number within the session), `start`, `end`, `offset_s` (seconds since the first lap started), `duration_s`, `speed_kph`, `status`, `fast` (true or false) and `streak` (streak number, or null);
- `streaks`: every flat streak with `first_lap`, `last_lap` (positions in `laps`), `laps`, `start`, `end`, `duration_s`, `fastest_s`, `slowest_s`, `spread_s` and `average_s`;
- the training's location, sport, lap count, fast-lap count, flat-streak count and the current settings.

The `laps` and `streaks` attributes are not written to the recorder database.

The example below needs the [ApexCharts card](https://github.com/RomRider/apexcharts-card) (install it through HACS as a *Dashboard* repository). It shows each lap as a grey bar, the flat streaks as a green line over the bars and the fast-lap limit as a red dashed line. Hovering a bar shows the lap number. Replace `kx_12345` with your own chip code as used in the entity IDs.

```yaml
type: vertical-stack
cards:
  - type: entities
    entities:
      - entity: select.sporthive_kx_12345_training
        name: Training
      - entity: sensor.sporthive_kx_12345_selected_training
        name: Started
        format: datetime
  - type: custom:apexcharts-card
    header:
      show: true
      title: Lap times
    # Must be longer than your longest training. The laps are placed in this
    # window by their time since the first lap, whatever the training's date.
    graph_span: 2h
    yaxis:
      - min: 0
        decimals: 0
    apex_config:
      xaxis:
        labels:
          show: false
      tooltip:
        x:
          formatter: |
            EVAL:function (value, opts) {
              return "Lap " + (opts.dataPointIndex + 1);
            }
    series:
      - entity: sensor.sporthive_kx_12345_selected_training
        name: Lap time
        type: column
        color: "#9e9e9e"
        unit: s
        data_generator: |
          const laps = entity.attributes.laps || [];
          return laps.map((lap) => [start.getTime() + lap.offset_s * 1000, lap.duration_s]);
      - entity: sensor.sporthive_kx_12345_selected_training
        name: Flat streak
        type: line
        color: "#2e7d32"
        stroke_width: 4
        unit: s
        data_generator: |
          const laps = entity.attributes.laps || [];
          return laps.map((lap) => [
            start.getTime() + lap.offset_s * 1000,
            lap.streak ? lap.duration_s : null,
          ]);
      - entity: sensor.sporthive_kx_12345_selected_training
        name: Fast-lap limit
        type: line
        color: "#e53935"
        stroke_width: 2
        stroke_dash: 6
        unit: s
        data_generator: |
          const laps = entity.attributes.laps || [];
          const limit = entity.attributes.fast_lap_max_s;
          return laps.map((lap) => [start.getTime() + lap.offset_s * 1000, limit]);
```

Notes:

- The x-axis has no labels, because the chart window is placed at the current time: the ApexCharts card only draws a window that ends now. The bars keep the real time between laps, so breaks between sessions stay visible.
- Very slow laps (for example a lap that includes a break) make the bars of the fast laps small. Add `max: 90` under `yaxis` to cut those off.
- The `EVAL:` tooltip formatter is optional JavaScript that the card runs in your browser. Remove the `tooltip` block if you do not want it.

For progress over time, use the *Statistics graph* card with the statistics `sporthive:<chip>_loc<location id>_fast_laps`, `_flat_streaks` or `_longest_flat_streak`.

## Configuration and ignoring activities

*Settings → Devices & services → MYLAPS Sporthive Custom Integration → Configure* has the fast-lap limit, the flat-streak margin and the minimum laps in a flat streak, and lists all activities. Tick the ones to ignore (for example a test session); they are left out of the sensors and statistics, and the statistics are rebuilt.

## Competition results from SpeedskatingResults.com

The integration can add your competition results from [SpeedskatingResults.com](https://speedskatingresults.com), using its public API. The data is provided by SpeedskatingResults.com; the API is free for non-commercial use.

**Find your skater ID**

1. Go to https://speedskatingresults.com and open a competition you skated.
2. Click your name. The address of your skater page ends in `s=` followed by a number, for example `https://speedskatingresults.com/index.php?p=18&s=123456`. That number (`123456` here) is your skater ID.

**Turn it on**

*Settings → Devices & services → MYLAPS Sporthive Custom Integration → Configure* → **SpeedskatingResults.com skater ID**: enter the number, or paste the whole address. Leave the field empty to turn it off again.

**What you get** (on a separate *SpeedskatingResults.com competitions* device, refreshed every 6 hours):

- *Personal record <distance> m* for every distance you skated (e.g. `sensor.speedskatingresults_com_competitions_personal_record_500_m`), in seconds. Attributes: `time` as shown on the site (e.g. `1.52,55`), `date`, `competition`, `location`, `url` (the full results of that race), `season_best_s` and `season_best` (current season, July–June), `last_result`, `result_count` and `results` (every result on that distance, newest first, each with its `url`).
- *Last competition*: the name of your most recent competition, with `date`, `location`, `url` (the competition page) and `results` (each distance with its time and `url`).
- *Competitions*: the number of competitions, with a `competitions` attribute listing all of them and their results.

A time that is not a time (for example `DQ`) is kept in the history but does not count for records.

## Privacy

Only the chip code, your MYLAPS account ID (needed to list your activities), the optional SpeedskatingResults.com skater ID and the training figures are stored. Chip labels and other personal fields from the API are not stored or shown. The local history is kept in `.storage/sporthive.<entry_id>` and the laps in `.storage/sporthive.<entry_id>.laps`; both are deleted when the integration is removed.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
pytest -q
```

Every push runs the tests, Home Assistant's `hassfest` check and the HACS validation (see `.github/workflows/validate.yml`).
