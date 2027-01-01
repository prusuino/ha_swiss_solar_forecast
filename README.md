# Swiss Solar Forecast for Home Assistant

[![marketplace_badge](https://img.shields.io/badge/Marketplace-Default-41BDF5.svg)](https://hacs.xyz/docs/marketplace/)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg)](https://github.com/prusuino/ha_swiss_solar_forecast/blob/main/LICENSE)
[![Release](https://img.shields.io/github/v/release/prusuino/ha_swiss_solar_forecast)](https://github.com/prusuino/ha_swiss_solar_forecast/releases)
[![Validate](https://github.com/prusuino/ha_swiss_solar_forecast/actions/workflows/validate.yml/badge.svg)](https://github.com/prusuino/ha_swiss_solar_forecast/actions/workflows/validate.yml)
[![Tests](https://github.com/prusuino/ha_swiss_solar_forecast/actions/workflows/tests.yml/badge.svg)](https://github.com/prusuino/ha_swiss_solar_forecast/actions/workflows/tests.yml)
[![Home Assistant](https://img.shields.io/badge/dynamic/json?url=https%3A%2F%2Fraw.githubusercontent.com%2Fprusuino%2Fha_swiss_solar_forecast%2Fmain%2Fhacs.json&query=%24.homeassistant&label=Home%20Assistant&suffix=%2B&color=41BDF5)](https://www.home-assistant.io/)
[![Quality scale](https://img.shields.io/badge/Quality%20Scale-Platinum-e5e4e2.svg)](https://developers.home-assistant.io/docs/core/integration-quality-scale/)
[![Downloads](https://img.shields.io/github/downloads/prusuino/ha_swiss_solar_forecast/total?label=Downloads&color=brightgreen)](https://github.com/prusuino/ha_swiss_solar_forecast/releases)
<a href="https://www.buymeacoffee.com/prusuino"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" height="20"></a>

![Swiss Solar Forecast](readme_header.png)

A Home Assistant custom integration that forecasts the output of your PV plant from the **MeteoSwiss local forecast**: global and diffuse radiation, air temperature, wind and precipitation, hour by hour for nine days, for every Swiss postal code — official open data, no account, no API key, no limit on the number of calls.

> **Open data only.** Everything comes from the files MeteoSwiss publishes under CC BY 4.0 on the federal geodata platform. The integration reads only the rows of your place with range requests: about 15 MB a day, where the files of a single model run weigh 160 MB.

## Highlights

- **Your roof from the solar cadastre**: type your address and tick the planes that carry modules; orientation and tilt are filled in
- **The MeteoSwiss forecast, on your roof**: global and diffuse radiation projected on every module plane, hour by hour for nine days
- **Mountains and valley sides count**: while the sun stands behind a ridge, only the diffuse light is counted
- **Follows the sky of the last hour**: the nearest measurement station corrects the hours ahead, without a meter and without a setting
- **Your plant as its own weather station**: with a yield meter it tells the sky over your roof, and the next hours follow it
- **Made for foggy winters**: in the season of low sun the measured sky is carried forward for hours, and on request a second weather model is mixed in
- **Learns from your own meter**: one factor per part of the sky, so trees, neighbouring buildings and soiling end up in the forecast
- **Snow and low stratus**: snow on the modules is taken out of the forecast; hours under low stratus are shown and learned on their own
- **Sensors that automations can use**: energy today and tomorrow, power now, today's peak and the start of the best three hours
- **Energy dashboard**: the forecast appears as *solar production forecast*, for one roof or several
- **Ask your voice assistant**: with a language model behind it, it tells when the sun shines most on your roof ([how it works](https://github.com/prusuino/ha_swiss_solar_forecast#voice-assistant))

![Example dashboard of a demo plant with the energy and power sensors, the two roof planes, the hourly forecast of today and the daily forecast of the next days](docs/dashboard.png)

[![Open in Marketplace](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=prusuino&repository=ha_swiss_solar_forecast&category=integration)

Unless you switch on the optional second weather model, everything comes from official Swiss open data; there is no account and no API key, and the corrections work without a setting; with a yield meter, two sensors also show how accurate the forecast was over the last 7 and 30 days. Setup is guided, and names are in German, English, French and Italian.

## Background

Since 2025 MeteoSwiss publishes its local forecast as open data: for every postal code of Switzerland, hour by hour, including the global and the diffuse radiation the models compute. That is exactly what a PV forecast needs. The usual services (Solcast, Forecast.Solar) estimate the radiation from satellite images and global models; here it comes from the national weather service's own high-resolution model, and it is free.

The forecast files are large (one file per parameter and run, all 5800 points of Switzerland). The integration reads only the rows of your point, with HTTP range requests, the way the [Swiss Meteo](https://github.com/prusuino/ha_swiss_meteo) integration does. The two integrations are independent: install either or both.

## What it provides

One device per plant, with these sensors for the plant (the planes' sum):

| Entity | Description |
|---|---|
| `sensor.swiss_solar_forecast_<id>_energy_today` | Expected energy of the local day, kWh. Attributes: `forecast`, today's hours as a list (see [The forecast as a curve](#the-forecast-as-a-curve)), the hourly power for nine days, the daily energy per day, whether the diffuse share came from the forecast, whether the terrain horizon, the self-calibration, the station correction and the correction by the kind of sky are at work, the second weather model while it is mixed in, the sky over the plant as its own meter tells it (`own_sky`, percent of a cloudless sky's radiation, see [The plant as its own weather station](#the-plant-as-its-own-weather-station)), and how many of today's hours count with what the yield meter measured. |
| `…_energy_tomorrow`, `…_energy_day_after_tomorrow` | The next two days (the day after tomorrow is disabled by default). Attribute `forecast`: the hours of that day as a list. |
| `…_energy_today_low`, `…_energy_tomorrow_low` | With a yield meter, from the 14th full day on: the cautious figure in kWh, for automations that must not count on the sun. About nine in ten of the past days delivered at least that much of what was forecast (see [The cautious figure](#the-cautious-figure)). Attributes: the factor on the forecast and the days it was learned from. |
| `…_energy_today_high`, `…_energy_tomorrow_high` | The same at the other end: about nine in ten of the past days stayed below it (disabled by default). |
| `…_confidence_tomorrow` | Only with the [second weather model](#a-second-weather-model): *high*, *medium* or *low*, by how far the two models are apart on tomorrow (*unknown* while one of them is missing). Attributes: the distance in percent of a cloudless day's radiation, and the same word for today and the day after tomorrow. |
| `…_energy_remaining_today` | What is still to come today, from now: the current hour pro rata, the later hours whole. |
| `…_power_now`, `…_power_next_hour` | The forecast AC power of the current and the next hour, W. |
| `…_peak_power_today`, `…_peak_time_today` | Today's highest hourly power and the middle of that hour. |
| `…_peak_power_tomorrow` | Tomorrow's peak (disabled by default). |
| `…_best_hours_today` | The start of today's three hours in a row with the most forecast energy — when to run what can wait for the sun (*unknown* on a day without yield). Attributes: the end of these hours, their energy in kWh and their share of the day in percent, the start for a run of one to six hours (`start_by_hours`), and the start and energy of tomorrow's three hours. |
| `…_typical_day_energy`, `…_forecast_vs_typical` | Only with planes chosen from the cadastre: the long-term expectation of a day of this month (attributes: tomorrow, the whole month, the figure per plane) and today's forecast as a percentage of it. |
| `…_snow_cover` | With the snow model switched on: the share of the modules under snow now, in percent (*unknown* while a run carries no precipitation forecast). Attributes: the cover per plane, the snow on the ground in millimetres of water, the hour from which the modules are expected to be free, and the energy the snow takes today. |
| `…_low_stratus_today` | The number of today's daylight hours the forecast sees under low stratus (*unknown* while a run carries no cloud layers). Attributes: these hours (local time), when the stratus is expected to open (empty when there is none or it stays until dusk), today's hours of daylight and the number of such hours tomorrow. |
| `…_terrain_horizon` | Diagnostics, with the terrain horizon switched on: the highest angle under which the terrain is seen, in degrees. Attributes: the direction of that point, the height of the place and the whole profile (direction → angle, north-east over south to north-west). |
| `…_station_correction` | Diagnostics: what the nearest measurement station received in the last hour, in percent of what was forecast for it (100 = as forecast; *unknown* at night, while hardly any light is forecast, without a station in reach or while it is silent). Attributes: the station and its distance, the measured and the forecast radiation, the time of the last measurement and the weight the difference has on the current hour; in the season of low sun the share of a cloudless sky's radiation the station received (`clear_sky_share`, percent) and how much of the current hour is taken from it (`clear_sky_weight`); and what the station taught for the hours further ahead: the factor under a clear, a mixed and a grey sky (empty while a sky has too few hours), the hours behind each, the number of hours learned and the last one; and the station's own shade: whether the sun stands in it now (`station_in_shade`, the station is then not asked) and, per compass bearing, the height of the sun up to which its sensor is in the shade (`station_shade`). |
| `…_calibration_factor` | Diagnostics, with a yield meter: the factor learned over all hours (1 = the model fits). Attributes: the factor of each of today's hours (local time), the factor per part of the sky (`azimuth/elevation`), the factor of the hours under low stratus and how many hours stand behind it, the number of hours learned, the last one, and the energy of today without the calibration. |
| `…_accuracy_7_days`, `…_accuracy_30_days` | Diagnostics, with a yield meter: the accuracy of the forecast that stood at the start of each day, over the last 7 and 30 full days, in percent. Attributes: the accuracy of the last forecast before each hour, the hourly accuracy, the bias, the number of days and the energy forecast and measured. |
| `…_run`, `…_requests_today`, `…_bytes_today` | Diagnostics: the model run in use — with the requests and bytes its read cost as attributes — and the requests and bytes read since midnight (disabled by default). |

A plant with several planes also gets, per plane, `…_plane<n>_energy_today`, `…_plane<n>_power_now` (enabled) and `…_plane<n>_energy_tomorrow`, `…_plane<n>_peak_power_today`, `…_plane<n>_typical_day_energy`, `…_plane<n>_forecast_vs_typical` (disabled by default). The plant's `energy_today` carries the planes' figures as an attribute as well.

The energy values refresh with every model run (hourly) and the time-dependent ones every five minutes.

## The model

For every forecast hour the integration takes the global radiation on the horizontal, the diffuse radiation, the air temperature, the wind and the precipitation from the MeteoSwiss local forecast and computes:

1. the sun's position in the middle of the hour,
2. the irradiance on the module plane: the direct beam — only for the share of the hour in which the sun stands above the terrain horizon — projected with the angle between sun and module normal; the diffuse light split into the bright ring around the sun, which comes from the sun's direction, and the rest of the sky, of which a plane sees the part the terrain leaves open (Hay & Davies); the ground reflection with an albedo of 0.2, or 0.6 while snow lies on the ground,
3. what the module glass reflects of light that falls in flat (Martin & Ruiz),
4. the cell temperature from the air temperature, the irradiance and the wind (Faiman; half of the forecast wind is taken to reach the modules) and the DC power of the plane with a temperature coefficient of −0.4 %/K,
5. the share of the modules that is free of snow,
6. the AC power after your system losses, clipped at the inverter limit when you set one, times the damping factor,
7. with a yield meter, the factor learned for the part of the sky the sun stands in.

Two things happen around this chain:

- **The hours just ahead follow the nearest station.** While the sun is up, the global radiation the nearest MeteoSwiss measurement station received in the last hour is set against what the model had forecast for the same ten-minute steps. The ratio (kept between 0.3 and 1.5) corrects the radiation of the running hour and, fading out, of the next three; what is taken away or added is direct light, the diffuse light stays. The nearer the station, the more its word counts: a station next door counts fully, one 15 km away half, and only stations within 25 km and within 300 m of the plant's height are asked at all. A station that falls silent is forgotten after 75 minutes. The sensor `…_station_correction` shows the ratio; switch the correction off under **Configure → Whole plant** if the station does not stand for your sky.
- **In winter the measured sky is carried forward.** Fog that lies over the station while the forecast shows a thin sun stays for hours, whatever ratio the last hour gave, and so does a sun that broke through where the forecast is grey. So in the season of low sun the share of a cloudless sky's radiation that the station received takes the place of a part of the forecast: with a station next door about four fifths of the running hour, half of the next one, a third of the one after that, and nothing any more after six hours. The season follows the sun's height at noon: below 25° (mid-November to the end of January) only this way counts, from 55° on (late April to late August) only the ratio, and in between they slide into each other. The weights come from a comparison of the MeteoSwiss model with six measurement stations of the plateau from September 2025 to December 2026.
- **The hours further ahead follow what the station taught.** A weather model is not wrong at random: it lets too much light through a broken sky or keeps a grey lid shut that opens, and it does so again the next time the sky looks the same. So every hour the station has finished is set against the forecast as it stood three hours before that hour, and sorted by the sky the forecast expected: *clear* (at least three quarters of what a cloudless sky would give), *grey* (less than 40 % of it) and *mixed* in between. For each kind the measured and the forecast radiation are summed, and their ratio becomes the factor on the forecast radiation of the coming hours with that sky. It takes over where the correction of the last hour fades, so the two never count twice, and it reaches as far as the forecast does. It is cautious: only hours with the sun at least 10° up count; a kind of sky needs six hours before its factor applies, is held near 1 while the hours are few and stands on the measurements alone after about thirty; the factor stays between 0.5 and 1.5; earlier hours fade (about sixty hours of memory per sky), so it follows the season; and the farther the station, the less of it is applied. The attributes of `…_station_correction` show the three factors and the hours behind them. It needs no meter and no request of its own, and goes with the same switch as the station correction.
- **The station's own shade is left out.** A measurement station stands somewhere too: a tree beside the sensor, a ridge the evening sun goes behind. While the sun is hidden from the sensor it measures the light of the sky alone, a fraction of what your plant a few kilometres away receives, and both corrections above would take that for cloud. So the station's record is read: ten-minute values since the start of the year, each set against what a cloudless sky gives at the sun's height. The sky is laid out in fields of 5° of compass bearing and 2.5° of the sun's height. A sunny day — at least two hours of full sun and no more than two stretches without it — counts for every field the sun passed from its first half hour of full sun on, as a day in the sun or a day in the shade; full sun in a field counts on any day. A field with two days in the shade and at least three times as many of them as days in the sun is taken to be in the shade, together with the fields below it that were never measured and the first five degrees above it; one value of full sun sets such a field free again. What the station measures while the sun stands in a shaded field, or in the ten minutes before and after, is used neither for the correction of the hours just ahead nor for what the weather model is judged by. A grey start of a day teaches nothing: that is what fog looks like, and under fog the station is asked as before. The record is read once in full (in January and February with the end of the year before, so that the low winter sun is covered), then once a day the rows added since; earlier days fade, so a felled tree is forgotten on the first sunny day. When the shade is first known, what was learned while it passed for cloud is dropped once: the factors of the clear and the mixed sky, and with a meter the calibration of the parts of the sky concerned. The attributes of `…_station_correction` show the shade.
- **The hours that are over stay as they were.** Every model run computes the whole day again, the morning included — with weather that may never have come. An hour that has ended therefore keeps the value it ended with (kept for two days, across restarts). With a yield meter, the day's energy of the plant counts the finished hours with what the meter measured in them; the planes keep their forecast, since no meter tells which of them fell short, so on such a day the planes can add up to more or less than the plant.

Should a run come without diffuse radiation, the diffuse share is estimated from the clearness index (Erbs). The attribute `diffuse_from_forecast` tells which case applies. Without a wind forecast a light breeze is assumed. The model knows the terrain and follows the snow, but it knows no trees, chimneys or neighbouring roofs: that is what the self-calibration learns from your meter. Without a meter, use the damping factor, or set up one entry per differently shaded part.

## A second weather model

In summer the weather models agree with each other and with the sky. In winter, when fog and low stratus lie over the plateau, they often do not, and then two models together are off by less than one alone. **Configure → Whole plant → Second weather model** mixes ICON-EU, the European model of the German weather service (DWD), into the MeteoSwiss forecast: a quarter in summer, up to three quarters in the darkest weeks. A comparison with the radiation six measurement stations of the plateau received from September 2025 to December 2026, for the forecast of the next day (100 % = every day exactly right):

| | MeteoSwiss model alone | with ICON-EU |
|---|---|---|
| December to February | 65 % | 71 % |
| March and April | 89 % | 90 % |
| May to August | 92 % | 92 % |
| September to November | 81 % | 83 % |

The comparison used the archived runs of the MeteoSwiss model ICON-CH2, not the local forecast this integration reads, because the local forecast is not archived; how much your plant gains can differ. The shares were chosen with the same data.

With two models there is also a word on how far to trust the forecast: the sensor `…_confidence_tomorrow`. When the models agree on the day, the confidence is *high*; when their radiation is apart by 16 % of a cloudless day or more, it is *low*. On 1206 days of the same stations, from two winters, the forecast missed by more than a fifth of a cloudless day on 19 % of the days with high, 27 % with medium and 33 % with low confidence. So *high* is no promise: sometimes both models are wrong together.

**It is off until you switch it on**, because these data do not come from a federal service. They are read from [Open-Meteo.com](https://open-meteo.com/), whose free service is for **non-commercial use** and needs no key. One small request every three hours carries the coordinates of the plant, rounded to two decimals (about a kilometre). When Open-Meteo does not answer, the last answer serves for twelve hours, after that the MeteoSwiss forecast stands alone. ICON-EU reaches five days ahead; the days after that come from MeteoSwiss. Snow, the cloud layers and temperature always do. Switching the option on or off starts the factors by the kind of sky anew; what the self-calibration learned stays.

## Terrain horizon

Switched on by default. After the setup the integration reads the terrain around the place once from the swisstopo elevation model through the federal geo API: 37 lines from north-east over south to north-west, 25 km long, a height every 50 m — five requests, about 2 MB, and never again unless the plant moves. From them it keeps the angle under which the terrain is seen in every direction.

For every forecast hour the sun is looked at every ten minutes. While it stands below the terrain in its direction, the direct beam of that part of the hour is left out; the diffuse light of the sky and the ground reflection stay. In the Mittelland this changes little (the horizon is a few degrees high, and a sun that low carries little energy); in an Alpine valley it moves the start and the end of the day by hours.

- The elevation model is the **bare terrain**: mountains, hills, valley sides. Trees and buildings are not in it — that is the job of the self-calibration.
- The MeteoSwiss radiation already contains the weather, but not the shadow of the ridge behind your house: the weather model sees the terrain in cells of a kilometre.
- The sensor `…_terrain_horizon` shows the highest angle and, as an attribute, the whole profile. Until the terrain is read (or while the geo API cannot be reached) the forecast simply runs without it; the next try follows by itself.
- To switch it off: the ⚙️ of the entry, **Configure → Whole plant**.

## Self-calibration

Name the yield meter at the setup, or open the ⚙️ of the entry, **Configure → Whole plant**, and choose under *Yield meter* the energy sensor that counts what the **modules of this entry** produce, all of them and no others: the total or daily counter of the inverter or of a meter, in Wh, kWh or MWh. If one meter counts two plants, put all the modules it counts into one entry; the same meter cannot be named in two entries, since each would learn from the yield of both. From then on:

- At every full hour the integration reads the meter and compares its increase with what the model had forecast for that hour (before any calibration).
- It keeps, per part of the sky — the sun's direction in steps of 15° and its height in steps of 10° — a running sum of counted and forecast energy in which older days fade (a memory of about two weeks), and from it a factor for that part of the sky. Every coming hour is multiplied with the factor of where the sun will stand in it and clipped at the inverter limit again. A tree shades the roof when the sun is behind it, whatever the clock says: what was learned keeps fitting as the days grow shorter or longer.
- A factor needs evidence: after one day it has hardly moved, after two to three weeks of productive days a part of the sky is trusted fully. Parts without evidence use the factor of the plant as a whole. The factors stay between 0.1 and 1.5.
- Hours the forecast sees under [low stratus](https://github.com/prusuino/ha_swiss_solar_forecast#low-stratus) are learned apart: one factor for all of them, wherever the sun stands behind the lid. They leave the factors of the sky alone — a week of fog does not pass for a shadow in the south-east — and the coming hours under low stratus are multiplied with their own factor. It follows the factor of the plant as a whole until it has evidence of its own, is trusted fully after about forty such hours and remembers about seventy of them, some ten grey days.
- Hours with next to no forecast (night, deep overcast), hours with snow on the modules, hours in which the meter did not move or jumped, and gaps in the readings teach nothing. Neither does the first increase after the meter stood still through hours with sun (a cloud meter that froze and catches up): it holds several hours in one. The day's energy counts it, so the sum is right again.

The sensor `…_calibration_factor` shows the factor over all hours and, as attributes, the factor of each of today's hours, the factor per part of the sky, the factor of the hours under low stratus, the number of hours learned and the energy of today as the model alone would have it. What was learned is kept across restarts. It starts anew when you pick another meter or change the figures of a plane or the inverter limit, and it is deleted when you remove the meter from the options.

Good to know:

- The meter must count the plant of this entry and nothing else, with a resolution of 0.01 kWh or better. A counter that only moves in steps of 1 kWh teaches nothing useful.
- The calibration learns *everything* that keeps the yield away from the model: shading, soiling — and also a plant that is throttled (battery full, export limit). If your plant is regularly curtailed, the factors learn the curtailment.
- Seasons shift the shadows. The fading memory follows them with a delay of a week or two.
- With the calibration on, leave the damping factors of the planes alone: a change starts the learning anew.

## The plant as its own weather station

A measurement station sees the sky some kilometres away. With a yield meter and a self-calibration that has learned at least 24 hours, the plant tells the sky over its own roof: every ten minutes the meter is read, and what it counted in the last hour is turned back into the light that must have fallen on the modules. The result, the share of a cloudless sky's radiation, is carried forward over the next hours, with less weight every hour. When a station is in reach too, the mean of both counts.

This works in the season of low sun, fully from November to January and fading out towards the end of April, when fog stays for hours; in summer clouds come and go too fast for it. Measured on a real plant on the plateau, 7 km from its station, on 344 daylight hours in November and December (100 % = every hour exactly right):

| Forecast of the next hour | Accuracy |
|---|---|
| weather models of the day before | 41 % |
| with the station | 71 % |
| with the plant itself | 75 % |
| with both | 76 % |

Three hours ahead little of the gain is left. It is one plant and one winter; yours can differ.

- The meter has to move at least three times an hour. One that reports once an hour tells no sky.
- Nothing is told while the inverter is at its limit, with snow on the modules, with a very low sun and while the sun does not reach the modules.
- A plant that is throttled (battery full, export limit) looks like a dark sky, and the next hours are then forecast too low.
- The self-calibration does not learn from this correction, so a wrong factor cannot confirm itself.

## Snow on the modules

Switched on by default. A module under snow produces nothing, and the radiation forecast knows nothing of it: the day after a snowfall is often the clearest of the week. The integration therefore follows the snow hour by hour from the forecast itself:

- **What falls.** Precipitation at 0.5 °C and colder counts as snow, at 2 °C and warmer as rain, in between as a mix. One millimetre of water — about a centimetre of fresh snow — covers a module completely.
- **Sliding.** The snow starts to slide when the modules warm up: with the air temperature and the irradiance on the plane (at −3 °C it takes about 240 W/m²). It then moves down by a share of the module length every hour that grows with the tilt: about 10 % at 30°, 17 % at 60°, nothing on a flat roof.
- **Melting.** Warm air melts 0.125 mm of water per hour and degree above freezing, the sun adds to it. This is what clears a flat roof.
- **The ground.** The same is followed for the ground, without the sliding. While snow lies there, more light is reflected onto steep planes.
- **The forecast.** The power of every plane is reduced by the share of its modules that is covered; the planes of a plant clear at different times.

What was worked out for the hours that are over is kept, across model runs and restarts, so a new run continues where the last one stood. After more than a day without data the snow starts at none.

With a **yield meter** the one error that matters most corrects itself: when the plant delivers most of what free modules would deliver in an hour the forecast shows them at least half covered, the modules are set free at once (somebody swept them, or the snow went earlier than expected). The opposite error — snow the forecast did not see — is not corrected.

The sensor `…_snow_cover` shows the covered share now and, as attributes, the cover per plane, the snow on the ground, the hour from which the modules are expected to be free and the energy the snow takes today.

Good to know:

- All of this is an **estimate**. The thresholds come from the literature (the sliding after Marion et al., the model NREL's SAM uses) and are not fitted to your roof: frameless modules, a snow guard at the eaves or a roof the wind sweeps behave differently. Expect the forecast to be right about *whether* snow lies on the modules more often than about the hour it goes.
- It follows the forecast, not a measurement: snowfall the forecast missed is missed here too, and so is snow that fell before the integration was set up.
- To switch it off: the ⚙️ of the entry, **Configure → Whole plant**.

## Low stratus

In autumn and winter cold air lies over the Plateau and in the valleys, and a layer of low stratus or fog closes it for hours or days while the sky above is clear. For a PV plant these are hours of their own kind: all the light is diffuse, and whether the lid opens at eleven, at two or not at all is the hardest thing a weather model has to tell on such a day.

The MeteoSwiss local forecast gives the cloud cover in layers. An hour counts as low stratus when

- the low clouds cover at least three quarters of the sky,
- the medium-high clouds cover no more than 30 % of it (a front has clouds at every height),
- no more than 0.1 mm of precipitation falls, and
- at least three quarters of the hour's light are diffuse. With the second weather model switched on, this is the light of both models together.

In the season of low sun the station nearby has a say too: when it stands in the sun, the running hour and, with a station close by, the next one do not count as low stratus. So does the [plant itself](#the-plant-as-its-own-weather-station).

The sensor `…_low_stratus_today` shows how many of today's daylight hours lie under it and, as attributes, which hours these are, when the stratus is expected to open and how many such hours tomorrow has.

Good to know:

- The hours are **shown, not corrected**: the radiation of the forecast already has the stratus in it, and the integration does not second-guess it. What changes is the [self-calibration](https://github.com/prusuino/ha_swiss_solar_forecast#self-calibration): with a yield meter these hours are learned on their own, so the next grey day is scaled with what the plant really made under the lid, and the factors of the sunny hours stay what they are.
- It follows the forecast: stratus the model does not see is not seen here either, and the hour it opens is the model's guess. Expect larger errors on such days than on any other.
- The thresholds are plain meteorological sense, not fitted to a plant or a region.
- The two cloud-layer files are read with every third model run, about 0.6 MB a day.

## Forecast accuracy

With a yield meter two diagnostics sensors tell how well the forecast did, `…_accuracy_7_days` and `…_accuracy_30_days`. Every full hour the meter's increase is set against two forecasts of that hour: the one that stood when the local day began — the one you plan the day with — and the last one made before the hour was over.

- **State: the day-ahead accuracy.** 100 % minus the days' errors (forecast at the start of the day against measured, each day's error counted as a positive number) as a share of the measured energy. A week of days that were each 10 % off gives 90 %; a day that was too high does not cancel one that was too low.
- `same_day_accuracy`: the same with the last forecast of every hour.
- `hourly_accuracy`: the same hour by hour, which is stricter — a cloud that came an hour early counts twice here and not at all in the day's sum.
- `bias`: whether the forecast was too high (+) or too low (−) on the whole, in percent of the measured energy.
- `days`, `days_day_ahead`, `forecast_kwh`, `measured_kwh`: what the figures stand on.

Only days of which at least 20 hours were counted enter the figures, and the running day never does, so the first value appears after the first full day. The figures compare the forecast as the sensors showed it, calibration and snow included. They are kept across restarts (the last 40 days) and start anew when you pick another meter or change the planes.

**Your figures make the forecast better for everyone.** Nothing is sent anywhere by itself. If you want to help, download the diagnostics of the entry (⋮ menu → *Download diagnostics*) and attach them to a [forecast accuracy report](https://github.com/prusuino/ha_swiss_solar_forecast/issues/new?template=forecast_accuracy.yml). The file carries, day by day for the last 30 days, the measured energy, the forecast and the day-ahead forecast, with what the calibration learned, what the station correction did and what it learned by the kind of sky — and neither your location nor the name of your meter or of the station.

## The cautious figure

The forecast is the best guess for a day, and a guess can miss: whether the fog lifts often decides over half a day's yield or more, and no forecast knows it the evening before. For a decision that must not go wrong – leaving the battery uncharged tonight, waiting with the hot water – `…_energy_tomorrow_low` and `…_energy_today_low` are the better figure.

They need no setting. The integration compares what the yield meter counted on each of the last 40 days with what was forecast when that day began, leaves the poorest tenth of the days aside and multiplies the forecast with the lowest share that remains. In a foggy winter that share can be a third, in a steady summer it is close to 1. Of the running day only the hours still to come are treated this way; what the meter has counted stands.

- They are plain numbers, used in a numeric state condition or trigger like every other sensor here.
- They are *unknown* until 14 full days are recorded, and only there with a yield meter.
- They learn from the season behind: after a change of weather it takes some weeks until the range fits again. About one day in ten still ends below the low figure.

## Damping by hand

Without a yield meter: compare `…_energy_today` with the daily energy of your inverter over a couple of weeks with mixed weather. If the forecast runs 10 % high, set the damping factor to 0.9; if one plane is partly shaded in the morning, a lower factor on that plane is the remedy.

## Voice assistant

If your voice assistant uses a language model (one of Home Assistant's conversation integrations for cloud or local models, with **Assist** selected under *Control Home Assistant*), it can read the forecast of your plant by itself, from Home Assistant 2026.10 on. **One step first:** expose a sensor of the plant, for example *Energy today*, under **Settings → Voice assistants → Expose**. Ask for example:

- "When does the sun shine most on the roof tomorrow?"
- "Should I run the washing machine today or tomorrow?"
- "How much solar power is still to come today?"

It gets the energy of today, tomorrow and the day after, what is still to come today, the peak, the best stretch of hours in the length you ask for, and on request every hour. With a yield meter it also gets the range the day will most likely end in, and with a roof from the cadastre the comparison with a typical day. Good to know:

- **Only for a plant you have exposed.** Without that the tool is not there. What you ask, and the answers, go to the model you have chosen.
- **Only reading.** The tool uses the forecast that is there anyway; nothing is requested, and nothing is switched on or off.
- **Not without a language model.** Home Assistant's built-in assistant only understands fixed sentences and does not use this.

## Automations

The sensors are plain numbers and timestamps, so the automation editor can use them directly:

- *Charge the car when more than 20 kWh are still to come today*: numeric state condition on `…_energy_remaining_today`.
- *Start the heat pump an hour before today's peak*: time trigger with an offset on `…_peak_time_today`.
- *Run the dishwasher in the best three hours*: time trigger on `…_best_hours_today`. For an appliance that runs two hours, the attribute `start_by_hours` holds the start of the best two: `{{ state_attr('sensor.swiss_solar_forecast_<id>_best_hours_today', 'start_by_hours')['2'] }}`.
- *Charge the battery from the grid tonight unless tomorrow is sunny for sure*: numeric state condition on `…_energy_tomorrow_low` below what the house needs.
- *Warn the evening before a poor day*: numeric state trigger on `…_energy_tomorrow` below a threshold at 20:00.

Two of them as YAML; replace `<id>` with the one in your entity ids.

**Start an appliance with the best three hours of the day** (time trigger):

```yaml
trigger:
  - trigger: time
    at: sensor.swiss_solar_forecast_<id>_best_hours_today
```

On a day without yield the sensor is *unknown*, so the trigger does not fire.

**Only when enough is still to come today** (numeric state condition):

```yaml
condition:
  - condition: numeric_state
    entity_id: sensor.swiss_solar_forecast_<id>_energy_remaining_today
    above: 20
```

## Energy dashboard

Open **Settings → Dashboards → Energy**, in the *Solar panels* section edit your production entity and pick **Swiss Solar Forecast** under *Solar production forecast*. The dashboard then draws the forecast next to the measured production. Several entries (roofs) can be ticked at once; the dashboard adds them up.

## The forecast as a curve

Energy optimisers and charts want the forecast hour by hour. The sensors `…_energy_today`, `…_energy_tomorrow` and `…_energy_day_after_tomorrow` carry it in the attribute `forecast`, each for its own day:

```yaml
forecast:
  - start: '2026-06-21T12:00:00+02:00'
    end: '2026-06-21T13:00:00+02:00'
    value: 5120
```

`start` and `end` are in local time, `value` is the mean power of the hour in W for the whole plant. The night's hours are in the list with 0, as far as the model run in use reaches back: its data start at midnight UTC, so after the first run of a new UTC day today's list begins an hour or two after local midnight and has 23 or 22 entries, not 24. The attribute is not written to the database.

A tool that reads a forecast from an entity attribute needs these names: the attribute `forecast`, the time in `start`, the power in `value`, and no scaling, as the values are in W already. To cover today and tomorrow, give it both sensors.

## Installation

### Home Assistant Marketplace (recommended)

1. Open **Settings → Marketplace** (Home Assistant 2026.11 or newer; on older versions open **HACS**), search for **"Swiss Solar Forecast"** and download it — or use the button, which opens the integration directly in your Marketplace:

   [![Open in Marketplace](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=prusuino&repository=ha_swiss_solar_forecast&category=integration)

2. Restart Home Assistant.

### Manual

1. Copy the `custom_components/swiss_solar_forecast` folder into your Home Assistant `config/custom_components/` directory.
2. Restart Home Assistant.

## Setup

**Settings → Devices & services → Add integration → Swiss Solar Forecast.**

1. **Place.** A name for the plant, then your Home Assistant location pre-filled on the map: move the marker onto your roof, or type a street address (every address of Switzerland is known; a building without a street address is found by the marker). If the plant has an energy sensor — the total or daily counter of the inverter — name it here as the **yield meter**: the forecast then learns from the plant itself (see [Self-calibration](https://github.com/prusuino/ha_swiss_solar_forecast#self-calibration)). The meter has to count exactly the modules of this entry. It can be named, changed or removed later as well.
2. **Roof planes.** The planes of that building from the Sonnendach cadastre, largest first, with orientation, tilt, area, suitability class (1 low … 5 top) and the long-term yield. Tick every plane that carries modules. The last entry, *Add a new plane by hand*, is for a plane the cadastre does not know (a garage on another building, a wrong outline, a ground-mounted plant): you then enter orientation and tilt yourself. Tick it together with the others if you need both; further planes by hand are added later with Reconfigure, one at a time.
3. **Figures, plane by plane.** For each ticked plane a form with a name, orientation and tilt from the cadastre (correct them if you know better), the installed peak power in kWp (the form tells how much the cadastre's area would hold), the system losses (14 % is a usual figure for wiring, inverter, soiling and mismatch), the inverter's AC limit (0 for none) and the damping factor (1 to start with). The MeteoSwiss forecast point nearest to the place is chosen automatically.

**Configure** (the entry's ⚙️) changes one plane's figures or, with *Whole plant*, the inverter limit, the yield meter and the corrections. **Reconfigure** (the entry's ⋮ menu) moves the plant or adds and removes planes: its list holds every plane the plant has, the ones entered by hand with their name, all of them ticked — leave a tick to keep the plane, remove it to remove the plane — and each plane's form comes with its current figures. Both keep the entities, their ids and history. A second plant at another place is a second entry.

## Removal

1. **Settings → Devices & services → Swiss Solar Forecast**, open the entry's menu (⋮) and choose **Delete**. Repeat for every plant. The entities, their history and the device go with the entry.
2. Remove the integration itself in the **Marketplace** (or HACS), then restart Home Assistant. With a manual installation, delete `custom_components/swiss_solar_forecast` instead.
3. If the forecast was selected in the energy dashboard, pick another forecast there or none.

## Troubleshooting

- **Sensors unavailable, repair notice "forecast not readable".** The MeteoSwiss files could not be read for several refreshes. Check the internet connection; the service itself is usually back within the hour. Nothing to do on your side.
- **Forecast far too high or too low.** Check azimuth (180 is south) and tilt first, then the peak power (DC, kWp, not the inverter's AC rating), then name a yield meter for the self-calibration or set the damping factor.
- **Terrain horizon sensor stays unknown.** The geo API could not be reached yet; the forecast runs without the terrain and the read is tried again by itself (after six hours, then at growing intervals).
- **Calibration factor does not move.** Look at the attributes: `samples` counts the learned hours. It needs a meter with a numeric state in Wh, kWh or MWh that rises during the hour, and an hour with a forecast worth comparing.
- **A sensor I expect is missing.** The day after tomorrow, tomorrow's peak, the run and traffic sensors and most of the sensors per plane are created disabled: open the device under **Settings → Devices & services** and enable them in their entity settings. The snow cover, terrain horizon and station correction sensors exist only while their feature is switched on, the calibration factor and the accuracy sensors only with a yield meter, and the two yardstick sensors only with planes chosen from the cadastre (see [What it provides](https://github.com/prusuino/ha_swiss_solar_forecast#what-it-provides)).
- **Snow cover or low stratus shows "unknown".** The model run in use came without a precipitation forecast (snow cover) or without cloud layers (low stratus).
- **Station correction shows "unknown".** It is night, hardly any light is forecast for the last hour, no measurement station lies within 25 km and within 300 m of the plant's height, or the station is silent (see [The model](https://github.com/prusuino/ha_swiss_solar_forecast#the-model)).
- **The accuracy sensors show no value yet.** Only days of which at least 20 hours were counted enter the figures, and the running day never does, so the first value appears after the first full day (see [Forecast accuracy](https://github.com/prusuino/ha_swiss_solar_forecast#forecast-accuracy)).
- **The calibration or the accuracy figures started anew.** Both do so when you pick another meter; the calibration also when you change the figures of a plane or the inverter limit, the accuracy figures when you change the planes (see [Self-calibration](https://github.com/prusuino/ha_swiss_solar_forecast#self-calibration)).
- **Diagnostics.** The entry's ⋮ menu → *Download diagnostics* contains the planes, the run, the traffic, the hourly figures, the terrain horizon in brief, what the calibration learned, the station correction with what it learned by the kind of sky and how much of the sky the station's own shade takes, and the accuracy day by day, with your location and the name of the meter redacted and the measurement station left out.

## Quality scale

The integration declares **Platinum** on the [Home Assistant integration quality scale](https://developers.home-assistant.io/docs/core/integration-quality-scale/). Bronze: a config flow with tests, unique ids for every entity, brand images, installation and removal instructions, a connection check before an entry is created, no duplicate entries, runtime data on the config entry. Silver on top of it: the sensors turn unavailable when the forecast cannot be read and that is logged once, entries unload cleanly, every setup and Configure parameter is documented, parallel updates are declared, and the tests cover more than 95 % of the code (the test workflow fails below that). Gold on top of that: a device per plant, a diagnostics download, a repair notice, a Reconfigure flow, entity names, icons and error messages from the translation files in German, English, French and Italian, rarely needed entities disabled by default, and documentation of the data updates, use cases, examples, known limitations and troubleshooting. Platinum on top of that: no Python dependencies and Home Assistant's own web session for every request, and the whole code is typed and checked by mypy in strict mode on every push. The tier is self-assessed, as it is for every custom integration; the per-rule status is in `custom_components/swiss_solar_forecast/quality_scale.yaml`.

## Notes

- **Update cadence.** MeteoSwiss publishes a new local forecast run every hour. The integration checks every 15 minutes with one HEAD request — a second one when the run of the current hour is not out yet, which is the case for a few minutes after the full hour — and reads the files only when the run has changed.
- **Reads sparingly**: one HEAD request every 15 minutes tells whether a new model run exists (two in the few minutes after the full hour, while the run of that hour is not out yet); only then are the parameter files read. Four of them cost about 160 KB together with every hourly run; the two cloud layers (about 40 KB each) are read with every third run; the temperature file is laid out differently and costs 2.3 MB, so it is read every six hours only. The series of a file that is not read are kept in between. That makes about 14 MB a day. While the sun is up, the nearest measurement station's file of the day (about 20 KB) is read once in 15 minutes: up to 1 MB a day in summer, a third of that in winter. Once per station its record of the year is read to learn where its sensor stands in the shade (up to 6 MB), and from then on once a day the rows added since (about 65 KB). The optional second weather model costs eight requests of a few kilobytes a day. Diagnostics sensors show the traffic.
- **Horizon.** Nine days hour by hour; the sensors show today, tomorrow and the day after, the attributes everything.
- **Units.** Energy in kWh, power in W; the hourly values are the mean power of the hour, so a value of 5000 W for the hour starting 12:00 means 5 kWh between 12:00 and 13:00.
- **Forecast point.** MeteoSwiss publishes the radiation for the centres of the postal codes. The integration takes the one nearest to your plant — not a measurement station or a mountain point that may lie closer, because those come without radiation.
- **Known limitations.** The terrain horizon knows no trees and buildings, and the self-calibration needs a meter and a couple of weeks; no bifacial or tracker systems; the inverter limit is a hard clip of the hourly mean, so short peaks above the limit inside an hour are not modelled; under low stratus the day stands and falls with the hour the forecast lets it open; the factors by the kind of sky need a station within 25 km and some days of each sky before they say anything (in midwinter a day has four or five hours that count), and they compare the forecast for your place with the sky above the station; the station's own shade is learned from the stretches that begin out of full sun, so what hides the sun from a station from sunrise on is not recognised, and at a very low sun (below about 10°) the record often cannot tell.

## Data source & license

Forecast data and station measurements: Federal Office of Meteorology and Climatology MeteoSwiss, open government data on data.geo.admin.ch, CC BY 4.0. Roof data: Sonnendach, Swiss Federal Office of Energy (SFOE), open government data through the federal geo API (api3.geo.admin.ch), source attribution required. Terrain: the elevation model of the Federal Office of Topography swisstopo (swissALTI3D), open government data through the same API. Address search: the federal address register through the same API. This integration is not affiliated with MeteoSwiss, the SFOE or swisstopo. The optional second weather model: ICON-EU of Germany's National Meteorological Service (Deutscher Wetterdienst, DWD), weather data by [Open-Meteo.com](https://open-meteo.com/), CC BY 4.0. See `NOTICE.md`.

## Disclaimer

The forecast is a model estimate from a weather forecast. Decisions about energy use, charging or selling are yours; the author accepts no liability for differences between forecast and real yield.

## License

Copyright (C) 2026 prusuino

Source code: GNU General Public License v3.0 (GPL-3.0) — see [LICENSE](https://github.com/prusuino/ha_swiss_solar_forecast/blob/main/LICENSE). You may use, change and share it; if you pass it on, changed or built into something else, that has to be under the same licence and with its source code. It comes without any warranty. Data sources and their attribution are listed in [NOTICE.md](https://github.com/prusuino/ha_swiss_solar_forecast/blob/main/NOTICE.md).

## Related integrations

- [Swiss Meteo](https://github.com/prusuino/ha_swiss_meteo) — the full MeteoSwiss forecast, station values, warnings, pollen and radar.
- [Swiss Solar Reference Price](https://github.com/prusuino/ha_swiss_solar_reference_price) — the quarterly reference market price for solar power fed into the grid.
- [Swiss Electricity Price](https://github.com/prusuino/ha_swiss_electricity_price) — the ElCom tariffs of your grid operator.
- [Swiss Public Alerts](https://github.com/prusuino/ha_swiss_public_alerts) — official Alertswiss warnings for your location
- [Swiss Earthquakes](https://github.com/prusuino/ha_swiss_earthquakes) — recent earthquakes from the Swiss Seismological Service on a map
- [Swiss Avalanche Bulletin](https://github.com/prusuino/ha_swiss_avalanche_bulletin) — SLF avalanche danger for your region
- [Swiss Waters](https://github.com/prusuino/ha_swiss_waters) — live water temperature, water level, discharge and flood danger of Swiss rivers and lakes
- [Swiss Hail Protection](https://github.com/prusuino/ha_swiss_hail_protection) — Swiss hail warnings for your blinds: the official VKF hail-protection signal or the MeteoSwiss hail radar around your location
- [Marstek Venus Surplus Control](https://github.com/prusuino/ha_venus_surplus_control) — runs a Marstek Venus battery from PV surplus, also next to an inverter battery
- [Swiss Charging Stations](https://github.com/prusuino/ha_swiss_charging_stations) — real-time availability and prices of public EV charging stations in Switzerland
- [Austrian Charging Stations](https://github.com/prusuino/ha_austrian_charging_stations) — real-time availability of public EV charging stations in Austria
- [Swiss Public Transport](https://github.com/prusuino/ha_swiss_transport) — departure boards and connections for Swiss public transport
- [Swiss Parking](https://github.com/prusuino/ha_swiss_parking) — real-time parking availability in Swiss cities
- [Swiss Shared Mobility](https://github.com/prusuino/ha_swiss_shared_mobility) — shared bikes, e-scooters and cars available near you in Switzerland
- [Innoxel Master 3](https://github.com/prusuino/ha_innoxel_master3) — local control for INNOXEL building automation
- [RD30 Digital Interface](https://github.com/prusuino/ha_rd30) — 30 contact inputs of an AK MODUL-BUS RD30 over a serial device server
- [Swiss Lottery](https://github.com/prusuino/ha_swiss_lottery) — the latest Swiss Lotto, EuroMillions and EuroDreams draws from Swisslos, your tickets checked against every draw, with a dashboard card
- [Swiss Webcams](https://github.com/prusuino/ha_swiss_webcams) — the weather cameras of MeteoSwiss and any webcam of your own, with a card for panoramas

## Support

Issues and ideas: [GitHub issues](https://github.com/prusuino/ha_swiss_solar_forecast/issues).
