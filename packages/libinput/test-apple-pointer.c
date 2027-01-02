// SPDX-License-Identifier: MIT
#include <assert.h>
#include "apple-pointer.h"

static double output(double speed)
{
	return speed * apple_pointer_curve(speed);
}

static void test_curve(void)
{
	/* A small move stays below one unit. At 320 mm/s half a large
	 * touchpad covers roughly 1700 units at the default setting. */
	assert(0.2 * apple_pointer_curve(10) < 1);
	assert(fabs(10 * apple_pointer_curve(40) - 60) < 1);
	assert(fabs(78 * apple_pointer_curve(320) - 1730) < 10);

	for (int i = 1; i <= 20000; i++) {
		double speed = i / 4.0;
		assert(isfinite(output(speed)));
		assert(output(speed) > output(speed - 0.25));
	}

	for (int i = 0; i < 2; i++) {
		double v = i ? 800 : 320, h = 0.001;
		double before = (output(v) - output(v - h)) / h;
		double after = (output(v + h) - output(v)) / h;
		assert(fabs(before - after) < 0.001);
	}
}

static void test_sweep(void)
{
	struct apple_pointer p = {0};
	double slow = apple_pointer_gain(&p, 0.08, 0, 10000);
	/* Start and stop without a ramp or residual sweep gain. */
	double fast = apple_pointer_gain(&p, 2, 0, 18333);
	assert(fabs(fast - apple_pointer_curve(240)) < 0.001);
	assert(fabs(apple_pointer_gain(&p, 0.08, 0, 26666) - slow) < 0.001);

	/* A missing report doubles both distance and elapsed time. */
	assert(fabs(apple_pointer_gain(&p, 4, 0, 43333) - fast) < 0.01);
	assert(fabs(apple_pointer_gain(&p, 2, 0, 51666) - fast) < 0.01);
	assert(fabs(apple_pointer_gain(&p, 2, 0, 59999) - fast) < 0.01);
	/* Same distance on a diagonal, including a direction change. */
	assert(fabs(apple_pointer_gain(&p, -1.2, 1.6, 68332) - fast) < 0.01);
}

static void test_targeting(void)
{
	struct apple_pointer p = {0};
	double fine = apple_pointer_gain(&p, 0.1, 0, 10000);
	double rough = apple_pointer_gain(&p, 0.3, 0, 18333);
	assert(fabs(rough - apple_pointer_curve(24)) < 0.001);
	/* Turns, reversals, pauses and invalid timestamps forget history. */
	assert(apple_pointer_gain(&p, 0, 0.1, 26666) == fine);
	apple_pointer_gain(&p, 0, 0.3, 34999);
	assert(apple_pointer_gain(&p, 0, -0.1, 43332) == fine);
	apple_pointer_gain(&p, 0, -0.3, 51665);
	assert(apple_pointer_gain(&p, 0, -0.1, 120000) == fine);
	apple_pointer_gain(&p, 0, -0.3, 130000);
	assert(apple_pointer_gain(&p, 0, -0.1, 130000) == fine);
	assert(apple_pointer_gain(&p, 0, -0.1, 1) == fine);
}

int main(void)
{
	test_curve();
	test_sweep();
	test_targeting();
}
