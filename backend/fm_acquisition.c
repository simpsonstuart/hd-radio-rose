/* A steady narrowband tone can dominate the cyclic-prefix correlation.
 * Detect it at a lag where a full OFDM band has little correlation, then
 * subtract its delayed copy from the scratch buffer used for acquisition. */
static void rose_fm_remove_acquisition_tone(float complex *samples, size_t count)
{
    const size_t lag = 32;
    float complex correlation = 0;
    float power = 0;
    for (size_t i = lag; i < count; i++)
    {
        correlation += samples[i] * conjf(samples[i - lag]);
        power += normf(samples[i - lag]);
    }

    const float magnitude = cabsf(correlation);
    if (magnitude > 0.8f * power)
    {
        const float complex rotation = correlation / magnitude;
        for (size_t i = count; i-- > lag;)
            samples[i] -= rotation * samples[i - lag];
    }
}
