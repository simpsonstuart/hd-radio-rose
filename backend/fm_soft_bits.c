/* FM soft decisions use each carrier's error over one OFDM block. */
static void rose_fm_partition_weights(float weights[PARTITION_DATA_CARRIERS])
{
    float sorted[PARTITION_DATA_CARRIERS];
    for (unsigned int k = 0; k < PARTITION_DATA_CARRIERS; k++)
    {
        const float error = weights[k];
        unsigned int j = k;
        while (j > 0 && sorted[j - 1] > error)
        {
            sorted[j] = sorted[j - 1];
            j--;
        }
        sorted[j] = error;
    }

    /* The median stabilizes the 32-symbol estimate without spreading a
     * narrow interferer's error across neighboring data carriers. */
    const float typical = sorted[PARTITION_DATA_CARRIERS / 2];
    const float scale = 20.0f * BLKSZ;
    for (unsigned int k = 0; k < PARTITION_DATA_CARRIERS; k++)
    {
        const float error = 0.75f * weights[k] + 0.25f * typical;
        weights[k] = scale / fmaxf(error, scale / 127.0f);
    }
}

static float rose_fm_carrier_weights(const sync_t *st, unsigned int first_ref,
                                    unsigned int partitions, float weights[FFT_FM])
{
    float sideband_error = 0.0f;
    for (unsigned int p = 0; p < partitions; p++)
    {
        const unsigned int first_data = first_ref + p * PARTITION_WIDTH_FM + 1;
        for (unsigned int k = first_data; k < first_data + PARTITION_DATA_CARRIERS; k++)
        {
            float error = 0.0f;
            for (unsigned int n = 0; n < BLKSZ; n++)
            {
                const float complex c = st->buffer[k][n];
                const float i = fabsf(crealf(c)) - 1.0f;
                const float q = fabsf(cimagf(c)) - 1.0f;
                error += i * i + q * q;
            }
            weights[k] = isfinite(error) ? error : INFINITY;
            sideband_error += weights[k];
        }
        rose_fm_partition_weights(&weights[first_data]);
    }
    return sideband_error;
}
