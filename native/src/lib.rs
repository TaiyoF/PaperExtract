//! Page-local geometry only. Text, reading order, and evidence stay in Python.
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
        let end = self.by_y.partition_point(|&(y, _)| y - center < radius);
        if limit.is_some_and(|maximum| end - start > maximum) {
            return None;
        }
        let mut indices: Vec<_> = self.by_y[start..end].iter().map(|&(_, i)| i).collect();
        indices.sort_unstable();
        Some(indices)
    }
}

type Guide = (f64, f64, f64);

// Guides are fixed for the table. Convert them once, not once per cell.
#[pyclass(frozen)]
struct Columns {
    guides: Vec<Guide>,
    em: f64,
}

#[pymethods]
impl Columns {
    #[new]
    fn new(guides: Vec<Guide>, em: f64) -> Self {
        Self { guides, em }
    }

    fn assign(&self, spans: Vec<(f64, f64)>) -> Option<Vec<usize>> {
        let mut slots = Vec::with_capacity(spans.len());
        for (left, right) in spans {
            let center = (left + right) / 2.0;
            let mut best = f64::INFINITY;
            let mut next = f64::INFINITY;
            let mut column = None;
            // A strict comparison preserves the first column in an exact tie.
            for (idx, &(a, b, c)) in self.guides.iter().enumerate() {
                let distance = (left - a)
                    .abs()
                    .min((center - b).abs())
                    .min((right - c).abs());
                if distance < best {
                    next = best;
                    best = distance;
                    column = Some(idx);
                } else if distance < next {
                    next = distance;
                }
            }
            let col = column?;
            if best > 1.55 * self.em
                || slots.last().is_some_and(|&last| col <= last)
                || (next - best < self.em * 0.12 && best > self.em * 0.3)
            {
                return None;
            }
            slots.push(col);
        }
        Some(slots)
    }
}

#[pymodule]
fn paperextract_accel(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("API_VERSION", 2)?;
    module.add_class::<RowIndex>()?;
    module.add_class::<Columns>()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn columns_preserve_gaps_and_reject_backtracking_and_ambiguity() {
        let cols = Columns::new(vec![(0., 2., 4.), (10., 12., 14.), (20., 22., 24.)], 10.);
        assert_eq!(cols.assign(vec![(0., 4.), (20., 24.)]), Some(vec![0, 2]));
        assert_eq!(cols.assign(vec![(20., 24.), (0., 4.)]), None);
        assert_eq!(cols.assign(vec![(5., 9.)]), None);
        assert_eq!(cols.assign(vec![(50., 54.)]), None);
        assert_eq!(cols.assign(vec![(0., 14.)]), Some(vec![0]));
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
}
