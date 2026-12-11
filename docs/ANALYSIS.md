# Manuscript analyses

All analyses run on GitHub Actions with the **Run analysis** workflow (Actions tab → Run analysis →
state `michigan`). They read the state's published pipeline release (`data-<state>-<version>`) and write:

- `results/<state>/tables/*.csv` (committed to the repository)
- `results/<state>/figures/*.png` (300 dpi, committed) and `*.pdf` (vector, in the release zip)
- `results/<state>/summary.md` and `key_numbers.json`: the headline numbers for the text
- release `results-<state>-<version>` with everything in one zip

Settings: `config/analysis.yml`. Code: `analysis/`. Test without internet: `python tests/run_analysis_synthetic.py`.

## Residents and hospital groups

Residents are 2020 Census blocks (population and internal point). Each block is routed from its
H3 resolution-8 hexagon; blocks in a hexagon without a road use the nearest road hexagon
(`pop_moved_to_road_cell`), and blocks without road access count as not covered.
Urban/rural: block point inside a 2020 Census Urban Area.

Main group (`main_group`): general acute and critical access hospitals with an emergency department.
Tables also report any hospital, general acute (with and without emergency department), critical
access, and in-state hospitals only.

## Tables

| Table | Content | Method |
|---|---|---|
| T1 hospitals, T1b list | Hospitals by category, emergency department, in-state / neighbouring state, beds | CMS Hospital General Information; beds from CMS Provider of Services (POS) |
| T2 coverage | % of residents within 10…120 min of the nearest hospital, by group; median, 90th percentile | Population-weighted over blocks |
| T2b urban/rural | Same, urban vs rural | 2020 Census Urban Areas |
| T3 equity | % beyond 15/30/60 min and median time for: urban, rural, age 65+, below poverty, households without a vehicle, uninsured, racial/ethnic minority, lowest-income tracts | ACS 5-year tract rates applied to block populations |
| T3b, T3c | Tract-level access and covariates; population-weighted OLS of log(mean minutes) with HC1 standard errors | |
| T4 validation | Agreement with OpenTimes: engine level (same tract points, our OSRM vs OpenTimes) and product level (our hexagon-to-hospital time vs OpenTimes tract-to-tract) | Mean/median difference, MAE, r, % within 5 min, agreement at 30/60 min |
| T5 sensitivity | Urban trips × 1.3, all trips × 1.15, without neighbouring-state hospitals, origin = block point or res-9 hexagon instead of res-8 hexagon, residents without road access | Aggregation check routes a population-weighted sample of 3,000 blocks |
| T6 closures, T6b, T6c | Hospitals open on 1 Jan 2015 and closed since (POS termination dates); access then vs now; hospitals opened since | A terminated record within 300 m of a current hospital is treated as a CCN change, not a closure. Closed hospitals are geocoded and routed. Every other termination within reach is reviewed by hand in `config/closures_review.csv` (decision: closure, conversion = inpatient care ended, merger_open = campus still operating under another CCN, specialty = not a general hospital; with a source). Only rows with include = 1 count as closures; terminations without a review are counted and flagged `unreviewed`. The review file can also give an address or coordinates for a record whose CMS address does not geocode. T6d counts the decisions |
| T7 competition, T7b | Residents by number of hospitals within 15/30/60 min; per hospital: residents within 30 min, average number of alternatives, residents with no alternative | Same overlap idea as Khanal et al. (2026) |
| T8 capacity | Enhanced 2SFCA (Luo & Qi 2009): 30-min catchment, weights 1.0 / 0.68 / 0.22 for 0–10 / 10–20 / 20–30 min; beds per 1,000 | Supply = in-state general acute + critical access beds; demand includes neighbouring-state residents near the border |
| T9 counties | County summary | |

## Figures

F1 study area and hospitals · F2 drive time to the nearest hospital · F3 overlap (hospitals within 30 min) ·
F4 coverage curves · F5 equity · F6 capacity-adjusted access · F7 change in drive time since 2015 ·
F8 validation scatter · F9 aggregation check.

Maps: equal-area projection (EPSG:5070), km scale bar, north arrow, Viridis colours, Census cartographic boundaries.

## Data sources (all free)

| Data | Source |
|---|---|
| Hospitals | CMS Hospital General Information (Care Compare) |
| Beds, opening and termination dates | CMS Provider of Services file (latest quarter) |
| Residents | 2020 Census TIGER/Line tabulation blocks (POP20) |
| Urban areas | 2020 Census Urban Areas (TIGER/Line 2024) |
| Demographics | American Community Survey 5-year (tract), Census API |
| Validation | OpenTimes (Snow, 2025), car, tract level |
| Tract points | 2020 Census population centres of tracts |
| Boundaries | Census cartographic boundary files 2023 (1:500,000) |

## Limitations to state in the paper

Free-flow speeds; POS termination does not always mean a physical closure (mergers, conversions);
ACS rates are applied uniformly within tracts; the 2SFCA ignores demand from beyond the routed area
for hospitals near the border; OpenTimes also uses OSRM and OpenStreetMap, so engine-level agreement
shows consistency rather than independent ground truth.
