# Forestry Road Gradient Checker

## License

Forestry Road Gradient Checker is free software. You may redistribute and modify it under the GNU General Public License as published by the Free Software Foundation, either version 2 or, at your option, any later version (GPL-2.0-or-later). See [LICENSE](LICENSE) for the full terms.

The plugin provides two QGIS Desktop toolbar actions under **Plugins → Forestry roads**. Use a ground DEM with elevations in metres in band 1. For the switchback site search, set the project to a projected CRS with metre units.

## Check a road

Select one continuous line feature and open **Forestry Road Gradient Checker**. Choose the road and DEM, set the station interval and side-slope reach, then click **Analyse selected road**. Use **Smart stations** to introduce stations at detected grade breaks. Drag interior stations on the profile to recalculate adjacent sections. In the table, **Highlight matches** labels the sections exceeding your grade threshold. Grades are signed in the analysis direction. Left and right are relative to that direction.

## Compare switchbacks

Open **Switchback Planner** and choose the DEM. Use **Place curve** to draw a circular bend with tangent approaches, or use **Find switchback sites** to search the current map extent. Choose the bend facing and start the search. Select a candidate layer and click a curve to inspect the profile. The site finder compares average grade between ground tie-ins. The manual preview colours show local ground grade over the chosen check distance.

**Compare cut and fill volumes** estimates preliminary geometric volumes for the selected candidate layer. Set formation width, cut and fill slopes in horizontal-to-vertical ratios, and the maximum lateral search distance. Inspect the fields `cut_m3`, `fill_m3`, and `vol_status` in the layer. The model uses a constant longitudinal grade and a level formation across the road. Ditches, crossfall, widening, and material shrink or swell require separate design assumptions.

Search results are temporary layers. Export candidates to a GeoPackage to keep them. Retain the original geometry, projected CRS and DEM when reopening candidates for calculations. The grade target is a planning input. Confirm the applicable design criteria, haul direction and field conditions for each project.
