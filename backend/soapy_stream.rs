// SoapyRemote consumes the protocol at stream setup. ROSE consumes the capture
// rate at configuration time. Keep the hardware selection and serial intact.
fn split_remote_options(args: &str) -> Result<(Args, Option<&'static str>, bool), SdrError> {
    let args = Args::from(args);
    if args.get("driver") != Some("remote") {
        return Ok((args, None, false));
    }
    let protocol = match args.get("remote:prot") {
        Some("tcp") => Some("tcp"),
        Some("udp") => Some("udp"),
        _ => None,
    };
    let lower_rate = match args.get("rose:capture_rate") {
        None => false,
        Some("960000") => true,
        Some(_) => return Err(SdrError::SoapyCall {
            func: "open",
            detail: "rose:capture_rate must be 960000".into(),
        }),
    };
    let device_args = args.iter().filter(|(key, _)| {
        *key != "rose:capture_rate" && (protocol.is_none() || *key != "remote:prot")
    }).collect();
    Ok((device_args, protocol, lower_rate))
}

#[cfg(test)]
#[test]
fn remote_options_preserve_device_selection() {
    let (device, protocol, lower_rate) = split_remote_options(concat!(
        "driver=remote,remote=radio.lan:55132,remote:driver=rtlsdr,remote:serial=1234,",
        "remote:prot=tcp,rose:capture_rate=960000",
    )).unwrap();
    assert_eq!(protocol, Some("tcp"));
    assert!(lower_rate);
    assert_eq!(device.get("remote"), Some("radio.lan:55132"));
    assert_eq!(device.get("remote:driver"), Some("rtlsdr"));
    assert_eq!(device.get("remote:serial"), Some("1234"));
    assert_eq!(device.get("remote:prot"), None);
    assert_eq!(device.get("rose:capture_rate"), None);
    assert_eq!(split_remote_options("driver=remote,remote:prot=udp").unwrap().1, Some("udp"));
    assert!(!split_remote_options("driver=remote,remote=radio.lan").unwrap().2);
    assert!(split_remote_options("driver=remote,rose:capture_rate=1").is_err());
    let (local, protocol, lower_rate) = split_remote_options("driver=rtlsdr,remote:prot=tcp").unwrap();
    assert_eq!(protocol, None);
    assert!(!lower_rate);
    assert_eq!(local.get("remote:prot"), Some("tcp"));
}
