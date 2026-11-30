import { derived, get, writable } from 'svelte/store';
import type { FilterToRasterMapping } from '$lib/types';
import { selectedPathogens, selectedAgeGroups, selectedSyndromes } from '$lib/stores/filter.store';
import {
  rasterLayers,
  updateRasterLayerVisibility,
  updateRasterLayerIsActive
} from '$lib/stores/raster.store';
import { loadRasterConfig, getLayerId } from '$lib/services/rasterConfig';

// Writable store — populated after config loads
export const filterToRasterMappings = writable<FilterToRasterMapping[]>([]);

/**
 * Load config and build filter-to-raster mappings for pathogen layers.
 * Called once at app startup.
 */
export async function loadFilterRasterMappings(): Promise<void> {
  const config = await loadRasterConfig();
  const mappings: FilterToRasterMapping[] = [];

  for (const layer of config.layers) {
    // Only pathogen layers have filter mappings. They match on the point data's
    // AGE_VAL / SYNDROME_VAL codes rather than labels, so a label rename (e.g.
    // "Community detected" -> "Self-limiting") can't silently unmatch a raster.
    if (layer.type !== 'Pathogen' || !layer.pathogen) continue;
    // Standard-error rasters share their prevalence raster's codes but aren't shown on
    // their own (the raster popup finds them by swapping _Pr for _SE), same as in the
    // Risk Factors menu.
    if (layer.path.endsWith('_SE.tif')) continue;
    if (!layer.ageGroupVal || !layer.syndromeVal) {
      console.warn(`Raster layer ${layer.path} has no ageGroupVal/syndromeVal; it won't match any filter selection.`);
      continue;
    }

    mappings.push({
      pathogen: layer.pathogen,
      ageGroupVal: layer.ageGroupVal,
      syndromeVal: layer.syndromeVal,
      layerId: getLayerId(layer.path)
    });
  }

  filterToRasterMappings.set(mappings);
}

// Derived store that calculates which raster layers should be visible based on filter selections
export const autoVisibleRasterLayers = derived(
  [selectedPathogens, selectedAgeGroups, selectedSyndromes, filterToRasterMappings],
  ([$selectedPathogens, $selectedAgeGroups, $selectedSyndromes, $filterToRasterMappings]) => {
    // If no filters are selected, no layers should be auto-shown
    if ($selectedPathogens.size === 0 && $selectedAgeGroups.size === 0 && $selectedSyndromes.size === 0) {
      return new Set<string>();
    }

    const matchingLayerIds = new Set<string>();

    // Selected age groups / syndromes are already stored as their codes.
    $filterToRasterMappings.forEach(mapping => {
      if (
        $selectedPathogens.has(mapping.pathogen) &&
        $selectedAgeGroups.has(mapping.ageGroupVal) &&
        $selectedSyndromes.has(mapping.syndromeVal)
      ) {
        matchingLayerIds.add(mapping.layerId);
      }
    });

    return matchingLayerIds;
  }
);

// Controls whether auto-matched raster layers are shown on the map
export const rasterVisualizationEnabled = writable(true);

// Subscribe to changes in the autoVisibleRasterLayers store and update layer visibility
let previousAutoShownLayers = new Set<string>();

export function initFilterRasterConnection() {
  return autoVisibleRasterLayers.subscribe(($autoVisibleRasterLayers) => {
    const enabled = get(rasterVisualizationEnabled);
    const currentLayers = get(rasterLayers);

    // Deactivate layers that are no longer matched by the current filter selection
    previousAutoShownLayers.forEach(layerId => {
      if (!$autoVisibleRasterLayers.has(layerId)) {
        const layer = currentLayers.get(layerId);
        if (layer && layer.autoShown) {
          updateRasterLayerVisibility(layerId, false);
          updateRasterLayerIsActive(layerId, false);
          rasterLayers.update(layers => {
            const l = layers.get(layerId);
            if (l) l.autoShown = false;
            return new Map(layers);
          });
        }
      }
    });

    // Activate newly matched layers; only activate/show on map if the toggle is on
    $autoVisibleRasterLayers.forEach(layerId => {
      const layer = currentLayers.get(layerId);
      if (layer && !layer.autoShown) {
        if (enabled) {
          updateRasterLayerIsActive(layerId, true);
          updateRasterLayerVisibility(layerId, true);
        }
        rasterLayers.update(layers => {
          const l = layers.get(layerId);
          if (l) l.autoShown = true;
          return new Map(layers);
        });
      }
    });

    previousAutoShownLayers = new Set($autoVisibleRasterLayers);
  });
}
