"""Use the tuner gain table and propagate driver errors on writes."""
from pathlib import Path
import sys


def replace_once(text, before, after):
    if text.count(before) != 1:
        raise RuntimeError(f"SoapyRTLSDR changed; expected one anchor: {before[:80]}")
    return text.replace(before, after, 1)


settings = Path(sys.argv[1]) / "Settings.cpp"
text = settings.read_text(encoding="utf-8")
text = replace_once(text, "#include <algorithm>", "#include <algorithm>\n#include <cmath>")
text = replace_once(text, '''    gainMode = automatic;
    SoapySDR_logf(SOAPY_SDR_DEBUG, "Setting RTL-SDR gain mode: %s", automatic ? "Automatic" : "Manual");
    rtlsdr_set_tuner_gain_mode(dev, gainMode ? 0 : 1);''', '''    if (rtlsdr_set_tuner_gain_mode(dev, automatic ? 0 : 1) != 0)
        throw std::runtime_error("rtlsdr_set_tuner_gain_mode failed");
    gainMode = automatic;''')
text = replace_once(text, '''        tunerGain = value;
        SoapySDR_logf(SOAPY_SDR_DEBUG, "Setting RTL-SDR Tuner Gain: %f", tunerGain);
        rtlsdr_set_tuner_gain(dev, (int) tunerGain * 10.0);''', '''        if (!std::isfinite(value))
            throw std::runtime_error("Invalid RTL-SDR tuner gain");
        const double bounded = std::max(gainMin, std::min(value, gainMax));
        const int requested = static_cast<int>(std::lround(bounded * 10.0));
        const int count = rtlsdr_get_tuner_gains(dev, nullptr);
        if (count <= 0)
            throw std::runtime_error("RTL-SDR did not report any tuner gains");
        std::vector<int> gains(count);
        const int read = rtlsdr_get_tuner_gains(dev, gains.data());
        if (read != count)
            throw std::runtime_error("RTL-SDR tuner gain table unavailable");
        const int gain = *std::min_element(gains.begin(), gains.end(), [requested](int a, int b) {
            return std::abs(a - requested) < std::abs(b - requested);
        });
        if (rtlsdr_set_tuner_gain(dev, gain) != 0)
            throw std::runtime_error("rtlsdr_set_tuner_gain failed");
        tunerGain = rtlsdr_get_tuner_gain(dev) / 10.0;''')
settings.write_text(text, encoding="utf-8")
