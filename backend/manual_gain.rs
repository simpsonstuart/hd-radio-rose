pub fn primary_gain<'a>(driver: &str, elements: &'a [GainElement]) -> Option<&'a GainElement> {
    match profile::lookup(driver) {
        Some(profile) => elements.iter().find(|g| g.name.eq_ignore_ascii_case(profile.agc_element)),
        None => elements.first(),
    }
}

pub fn bounded_gain(element: &GainElement, db: f64) -> Result<f64, SdrError> {
    let min = element.min_db;
    let max = element.max_db;
    let step = element.step_db;
    if !db.is_finite() || !min.is_finite() || !max.is_finite() || min > max {
        return Err(SdrError::SoapyCall {
            func: "set_gain",
            detail: format!("Invalid value or range for {}", element.name),
        });
    }
    let db = db.clamp(min, max);
    // Keep both endpoints reachable even if the span is not a multiple of Step.
    if db == min || db == max || !step.is_finite() || step <= 0.0 {
        return Ok(db);
    }
    Ok((min + ((db - min) / step).round() * step).clamp(min, max))
}

#[cfg(test)]
mod rose_manual_gain_tests {
    use super::*;

    #[test]
    fn manual_gain_uses_hardware_limits_and_steps() {
        let gain = GainElement {
            name: "Gain".into(), min_db: 0.0, max_db: 59.0, step_db: 2.0, current_db: 20.0,
        };
        assert_eq!(bounded_gain(&gain, -5.0).unwrap(), 0.0);
        assert_eq!(bounded_gain(&gain, 58.3).unwrap(), 58.0);
        assert_eq!(bounded_gain(&gain, 99.0).unwrap(), 59.0);
        assert!(bounded_gain(&gain, f64::NAN).is_err());
        assert_eq!(primary_gain("sdrplay", &[gain]).unwrap().max_db, 59.0);
    }
}
