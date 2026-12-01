#include <assert.h>
#include <string.h>
#include "private.h"
#include "fm_acquisition.c"
#include "fm_soft_bits.c"

static void test_acquisition_tone(void)
{
    float complex samples[512], original[512];
    for (unsigned int n = 0; n < 512; n++)
        samples[n] = CMPLXF(cosf(0.29f * n), sinf(0.29f * n));
    rose_fm_remove_acquisition_tone(samples, 512);
    for (unsigned int n = 32; n < 512; n++)
        assert(normf(samples[n]) < 1e-6f);

    /* Low lag coherence exercises the normal acquisition path. */
    uint32_t state = 187153;
    for (unsigned int n = 0; n < 512; n++)
    {
        state = state * UINT32_C(1664525) + UINT32_C(1013904223);
        samples[n] = CMPLXF((state >> 24) / 128.0f - 1.0f, ((state >> 16) & 255) / 128.0f - 1.0f);
    }
    memcpy(original, samples, sizeof(original));
    rose_fm_remove_acquisition_tone(samples, 512);
    assert(memcmp(original, samples, sizeof(original)) == 0);
}

static void test_carrier_weights(void)
{
    static sync_t sync;
    /* Include the four extended partitions used in MP11. */
    const unsigned int partitions = PM_PARTITIONS + 4;
    const unsigned int upper_ref = UB_END - partitions * PARTITION_WIDTH_FM;
    float weights[FFT_FM];
    for (unsigned int k = 0; k < FFT_FM; k++)
    {
        weights[k] = -1.0f;
        for (unsigned int n = 0; n < BLKSZ; n++)
            sync.buffer[k][n] = CMPLXF(1.5f, -0.5f);
    }

    /* A narrow interferer lowers confidence in just its own data carrier. */
    const unsigned int noisy = upper_ref + 3;
    for (unsigned int n = 0; n < BLKSZ; n++)
        sync.buffer[noisy][n] = CMPLXF(20.0f, -20.0f);
    const float lower_error = rose_fm_carrier_weights(&sync, LB_START, partitions, weights);
    const float upper_error = rose_fm_carrier_weights(&sync, upper_ref, partitions, weights);
    assert(upper_error > lower_error);
    assert(weights[noisy] < 0.1f);
    assert(weights[upper_ref + 2] == 40.0f);
    assert(weights[LB_START + 1] == 40.0f);
    assert(weights[LB_START] == -1.0f);
    assert(weights[upper_ref] == -1.0f);
    assert(weights[UB_END] == -1.0f);

    /* A singular equalizer output produces an erasure and clean bins cap at 127. */
    const unsigned int first = LB_START + 1;
    for (unsigned int k = first; k < first + PARTITION_DATA_CARRIERS; k++)
        for (unsigned int n = 0; n < BLKSZ; n++)
            sync.buffer[k][n] = CMPLXF(1.0f, -1.0f);
    sync.buffer[first][0] = CMPLXF(NAN, 0.0f);
    const float invalid_error = rose_fm_carrier_weights(&sync, LB_START, 1, weights);
    assert(isinf(invalid_error));
    assert(weights[first] == 0.0f);
    assert(fabsf(weights[first + 1] - 127.0f) < 0.001f);
}

int main(void)
{
    test_acquisition_tone();
    test_carrier_weights();
    return 0;
}
