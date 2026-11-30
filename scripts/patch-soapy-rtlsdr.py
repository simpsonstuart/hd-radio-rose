"""Use the tuner gain table and propagate driver errors on writes."""
from pathlib import Path
import sys


def replace_once(text, before, after):
    if text.count(before) != 1:
        raise RuntimeError(f"SoapyRTLSDR changed; expected one anchor: {before[:80]}")
    return text.replace(before, after, 1)


root = Path(sys.argv[1])
settings = root / "Settings.cpp"
text = settings.read_text(encoding="utf-8")
text = replace_once(text, "#include <algorithm>", "#include <algorithm>\n#include <cmath>")
text = replace_once(text, '''        std::vector<int> gains(num_gains);
        rtlsdr_get_tuner_gains(dev, gains.data());
        gainMin = *std::min_element(gains.begin(), gains.end()) / 10.0;
        gainMax = *std::max_element(gains.begin(), gains.end()) / 10.0;''', '''        tunerGains.resize(num_gains);
        if (rtlsdr_get_tuner_gains(dev, tunerGains.data()) != num_gains)
            tunerGains.clear();
        if (!tunerGains.empty())
        {
            std::sort(tunerGains.begin(), tunerGains.end());
            gainMin = tunerGains.front() / 10.0;
            gainMax = tunerGains.back() / 10.0;
        }''')
text = replace_once(text, '    args["index"] = std::to_string(deviceId);', '''    args["index"] = std::to_string(deviceId);
    std::string gainSteps;
    for (const int gain : tunerGains)
    {
        if (!gainSteps.empty()) gainSteps += ',';
        gainSteps += std::to_string(gain);
    }
    args["rose_tuner_gains_tenths"] = gainSteps;''')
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
        if (tunerGains.empty())
            throw std::runtime_error("RTL-SDR did not report any tuner gains");
        const int gain = *std::min_element(tunerGains.begin(), tunerGains.end(), [requested](int a, int b) {
            return std::abs(a - requested) < std::abs(b - requested);
        });
        if (rtlsdr_set_tuner_gain(dev, gain) != 0)
            throw std::runtime_error("rtlsdr_set_tuner_gain failed");
        tunerGain = rtlsdr_get_tuner_gain(dev) / 10.0;''')
settings.write_text(text, encoding="utf-8")

header = root / "SoapyRTLSDR.hpp"
text = replace_once(header.read_text(encoding="utf-8"), "#include <atomic>", "#include <atomic>\n#include <vector>")
text = replace_once(text, "    double gainMin, gainMax;", "    double gainMin, gainMax;\n    std::vector<int> tunerGains;")
header.write_text(text, encoding="utf-8")
