//! Page-local geometry only. Extraction rules, reading order, and evidence stay in Python.
use pyo3::prelude::*;

#[pyclass(frozen)]
struct RowIndex {
    by_y: Vec<(f64, usize)>,
}

#[pymethods]
impl RowIndex {
    #[new]
    fn new(centers: Vec<f64>) -> Self {
        let mut by_y: Vec<_> = centers
            .into_iter()
            .enumerate()
            .filter(|(_, y)| y.is_finite())
            .map(|(i, y)| (y, i))
            .collect();
        by_y.sort_unstable_by(|a, b| a.0.total_cmp(&b.0));
        Self { by_y }
    }

    /// Preserve input order even for repeated coordinates and unsorted PDF streams.
    #[pyo3(signature = (center, radius, limit=None))]
    fn band(&self, center: f64, radius: f64, limit: Option<usize>) -> Option<Vec<usize>> {
        if !center.is_finite() || radius.is_nan() || radius <= 0.0 {
            return Some(Vec::new());
        }
        // Subtract first, as in abs(y - center) < radius in the reference code.
        let start = self.by_y.partition_point(|&(y, _)| y - center <= -radius);
        let end = start + self.by_y[start..].partition_point(|&(y, _)| y - center < radius);
        if limit.is_some_and(|maximum| end - start > maximum) {
            return None;
        }
        let mut indices: Vec<_> = self.by_y[start..end].iter().map(|&(_, i)| i).collect();
        indices.sort_unstable();
        Some(indices)
    }
}

type Guide = (f64, f64, f64);
type NearestGuide = (usize, f64, Option<f64>);

fn span_distance(left: f64, center: f64, right: f64, (a, b, c): Guide) -> Option<f64> {
    let d0 = (left - a).abs();
    let d1 = (center - b).abs();
    let d2 = (right - c).abs();
    if d0.is_nan() || d1.is_nan() || d2.is_nan() {
        None
    } else {
        Some(d0.min(d1).min(d2))
    }
}

// Guides are fixed for the table. Convert them once, not once per cell.
#[pyclass(frozen)]
struct GuideIndex {
    guides: Vec<Guide>,
}

#[pymethods]
impl GuideIndex {
    #[new]
    fn new(guides: Vec<Guide>) -> Self {
        Self { guides }
    }

    /// Return (nearest_index, nearest_distance, second_distance) for each span.
    /// Exact ties preserve the first guide index; empty guides or NaN yield None.
    fn nearest(&self, spans: Vec<(f64, f64)>) -> Vec<Option<NearestGuide>> {
        if self.guides.is_empty() {
            return vec![None; spans.len()];
        }
        let mut out = Vec::with_capacity(spans.len());
        for (left, right) in spans {
            let center = (left + right) / 2.0;
            let mut best_idx = None;
            let mut best = f64::INFINITY;
            let mut second: Option<f64> = None;
            let mut valid = true;
            // A strict comparison preserves the first guide in an exact tie.
            for (idx, &guide) in self.guides.iter().enumerate() {
                let Some(distance) = span_distance(left, center, right, guide) else {
                    valid = false;
                    break;
                };
                match best_idx {
                    None => {
                        best_idx = Some(idx);
                        best = distance;
                    }
                    Some(_) if distance < best => {
                        second = Some(best);
                        best = distance;
                        best_idx = Some(idx);
                    }
                    Some(_) if second.is_none_or(|current| distance < current) => {
                        second = Some(distance);
                    }
                    Some(_) => {}
                }
            }
            out.push(if valid {
                best_idx.map(|idx| (idx, best, second))
            } else {
                None
            });
        }
        out
    }
}

#[pymodule]
fn paperextract_accel(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("API_VERSION", 3)?;
    module.add_class::<RowIndex>()?;
    module.add_class::<GuideIndex>()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn guide_index_reports_nearest_two_distances_and_preserves_ties() {
        let index = GuideIndex::new(vec![(0., 2., 4.), (10., 12., 14.), (20., 22., 24.)]);
        assert_eq!(
            index.nearest(vec![(0., 4.), (20., 24.), (5., 9.), (50., 54.), (0., 14.)]),
            vec![
                Some((0, 0.0, Some(10.0))),
                Some((2, 0.0, Some(10.0))),
                Some((0, 5.0, Some(5.0))),
                Some((2, 30.0, Some(40.0))),
                Some((0, 0.0, Some(0.0))),
            ]
        );
    }

    #[test]
    fn guide_index_checks_left_center_and_right_edges_independently() {
        let index = GuideIndex::new(vec![(10., 20., 30.), (100., 110., 120.)]);
        // Left edge hits guide 0 at distance 0 (center=14, right=18).
        assert_eq!(
            index.nearest(vec![(10., 18.)]),
            vec![Some((0, 0.0, Some(90.0)))]
        );
        // Center hits guide 0 at distance 0 (left=15, right=25).
        assert_eq!(
            index.nearest(vec![(15., 25.)]),
            vec![Some((0, 0.0, Some(85.0)))]
        );
        // Right edge hits guide 1 at distance 0 (left=80, center=100; guide 0 is 70 away).
        assert_eq!(
            index.nearest(vec![(80., 120.)]),
            vec![Some((1, 0.0, Some(70.0)))]
        );
    }

    #[test]
    fn guide_index_handles_single_empty_and_nonfinite_inputs() {
        let single = GuideIndex::new(vec![(10., 12., 14.)]);
        assert_eq!(single.nearest(vec![(11., 15.)]), vec![Some((0, 1.0, None))]);
        assert_eq!(single.nearest(vec![]), vec![]);

        let empty = GuideIndex::new(vec![]);
        assert_eq!(empty.nearest(vec![]), vec![]);
        assert_eq!(empty.nearest(vec![(0., 4.), (10., 14.)]), vec![None, None]);

        let index = GuideIndex::new(vec![(0., 2., 4.), (10., 12., 14.)]);
        assert_eq!(
            index.nearest(vec![(f64::NAN, 4.), (0., f64::NAN)]),
            vec![None, None]
        );

        let wide = GuideIndex::new(vec![(-1e308, -1e308, -1e308)]);
        assert_eq!(
            wide.nearest(vec![(1e308, 1e308)]),
            vec![Some((0, f64::INFINITY, None))]
        );
    }

    #[test]
    fn band_is_open_and_keeps_source_order() {
        let rows = RowIndex::new(vec![12., 10., 11., 10., 9., 8., f64::NAN]);
        assert_eq!(rows.band(10., 2., None), Some(vec![1, 2, 3, 4]));
        assert_eq!(rows.band(10., 1., Some(2)), Some(vec![1, 3]));
        assert_eq!(rows.band(10., 2., Some(2)), None);
        assert_eq!(rows.band(10., 0., None), Some(vec![]));
        assert_eq!(rows.band(f64::NAN, 1., None), Some(vec![]));
    }

    #[test]
    fn band_excludes_boundaries_before_applying_limit_and_handles_rounding() {
        let rows = RowIndex::new(vec![8., 10., 10., 12.]);
        assert_eq!(rows.band(10., 2., Some(2)), Some(vec![1, 2]));
        assert_eq!(rows.band(10., 2., Some(1)), None);

        let edges_only = RowIndex::new(vec![8., 12.]);
        assert_eq!(edges_only.band(10., 2., Some(0)), Some(vec![]));

        // 10.46 - 10.0 > 0.46 in f64 (outside), while 100.46 - 100.0 < 0.46 (inside).
        let outer = RowIndex::new(vec![9.54, 10.46]);
        assert_eq!(outer.band(10.0, 0.46, Some(0)), Some(vec![]));
        let inner = RowIndex::new(vec![99.54, 100.46]);
        assert_eq!(inner.band(100.0, 0.46, Some(2)), Some(vec![0, 1]));
        assert_eq!(inner.band(100.0, 0.46, Some(1)), None);

        let specials = RowIndex::new(vec![-0.0, 0.0, f64::INFINITY, f64::NEG_INFINITY, f64::NAN]);
        assert_eq!(specials.band(0.0, f64::INFINITY, Some(2)), Some(vec![0, 1]));
        assert_eq!(specials.band(0.0, -1.0, Some(0)), Some(vec![]));
        assert_eq!(specials.band(f64::INFINITY, 1.0, Some(0)), Some(vec![]));
    }
}
