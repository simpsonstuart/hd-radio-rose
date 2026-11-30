// SoapyRemote consumes this option at stream setup. Keep the other device
// arguments intact, including the remote hardware selection and serial.
fn split_remote_protocol(args: &str) -> (Args, Option<&'static str>) {
    let args = Args::from(args);
    if args.get("driver") != Some("remote") {
        return (args, None);
    }
    let protocol = match args.get("remote:prot") {
        Some("tcp") => "tcp",
        Some("udp") => "udp",
        _ => return (args, None),
    };
    let device_args = args.iter().filter(|(key, _)| *key != "remote:prot").collect();
    (device_args, Some(protocol))
}

#[cfg(test)]
#[test]
fn remote_protocol_preserves_device_selection() {
    let (device, protocol) = split_remote_protocol(
        "driver=remote,remote=radio.lan:55132,remote:driver=rtlsdr,remote:serial=1234,remote:prot=tcp",
    );
    assert_eq!(protocol, Some("tcp"));
    assert_eq!(device.get("remote"), Some("radio.lan:55132"));
    assert_eq!(device.get("remote:driver"), Some("rtlsdr"));
    assert_eq!(device.get("remote:serial"), Some("1234"));
    assert_eq!(device.get("remote:prot"), None);
    assert_eq!(split_remote_protocol("driver=remote,remote:prot=udp").1, Some("udp"));
    assert_eq!(split_remote_protocol("driver=remote,remote=radio.lan").1, None);
    let (local, protocol) = split_remote_protocol("driver=rtlsdr,remote:prot=tcp");
    assert_eq!(protocol, None);
    assert_eq!(local.get("remote:prot"), Some("tcp"));
}
