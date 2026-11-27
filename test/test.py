"""Deterministic Cocotb tests for the 12x8 RO-TRNG digital sampling path.

TEST_MODE disables all ring oscillators and routes uio_in[7:0] through the
96 sampling DFFs and output selection. Test results are deterministic in both
RTL and gate-level simulation; they do not prove physical entropy.
"""

import cocotb
from cocotb.triggers import Timer


async def delay(ns=30):
    await Timer(ns, unit="ns")


async def reset(dut):
    dut.clk.value = 0
    dut.rst_n.value = 0
    dut.ena.value = 1
    dut.ui_in.value = 0
    dut.uio_in.value = 0
    await delay(100)
    assert int(dut.uo_out.value) == 0
    dut.rst_n.value = 1
    await delay(100)


async def clock_pulse(dut):
    # Period is intentionally long, to accommodate gate-level cell delays.
    dut.clk.value = 0
    await delay(100)
    dut.clk.value = 1
    await delay(100)
    value = int(dut.uo_out.value)
    dut.clk.value = 0
    await delay(50)
    return value


def controls(group, run=1, test=1, unused=0):
    """4-bit group code (0..11 valid; 12..15 reserved): high bit ui_in[5]."""
    assert 0 <= group < 16
    return (((unused & 0x3) << 6) | (((group >> 3) & 1) << 5)
            | ((test & 1) << 4) | ((run & 1) << 3) | (group & 0x7))


@cocotb.test()
async def test_all_groups_and_sample_capture(dut):
    await reset(dut)
    assert int(dut.uio_oe.value) == 0
    assert int(dut.uio_out.value) == 0

    patterns = [0xA5, 0x3C, 0x81, 0x5A, 0xC3, 0xF0, 0x0F, 0x96,
                0x69, 0x12, 0xE7, 0x4B]

    for group, pattern in enumerate(patterns):
        # During TEST_MODE, only the selected group's DFFs see the input.
        dut.ui_in.value = controls(group, run=1, test=1, unused=group & 7)
        dut.uio_in.value = pattern
        await delay(100)

        actual = await clock_pulse(dut)
        assert actual == pattern, (
            f"Group {group}: sampled 0x{actual:02X}, expected 0x{pattern:02X}"
        )

        # Input changes without a clock edge must not change Q.
        dut.uio_in.value = pattern ^ 0xFF
        await delay(100)
        assert int(dut.uo_out.value) == pattern, (
            f"Group {group}: output changed without a sampling edge"
        )

        # A second rising edge must capture the new byte.
        new_pattern = pattern ^ 0xFF
        assert await clock_pulse(dut) == new_pattern

        # The bidirectional bus is input-only in all configurations.
        assert int(dut.uio_oe.value) == 0
        assert int(dut.uio_out.value) == 0

    # All unselected groups were sampled with zero during subsequent clocks.
    # Switching back to group 0 without a new edge exposes its stored zero.
    dut.ui_in.value = controls(0, run=1, test=1)
    await delay(100)
    assert int(dut.uo_out.value) == 0


@cocotb.test()
async def test_run_enable_and_global_enable(dut):
    await reset(dut)

    dut.ui_in.value = controls(5, run=1, test=1)
    dut.uio_in.value = 0xD6
    assert await clock_pulse(dut) == 0xD6

    # RUN low clears sampled outputs on the next sampling clock.
    dut.ui_in.value = controls(5, run=0, test=1)
    assert await clock_pulse(dut) == 0

    # RUN high captures again.
    dut.ui_in.value = controls(5, run=1, test=1)
    dut.uio_in.value = 0x69
    assert await clock_pulse(dut) == 0x69

    # Tiny Tapeout ena low has the same disabling effect on next sample.
    dut.ena.value = 0
    assert await clock_pulse(dut) == 0
    dut.ena.value = 1
    assert await clock_pulse(dut) == 0x69


@cocotb.test()
async def test_async_reset_and_group_isolation(dut):
    await reset(dut)

    # Sample group 2 only, then observe an unselected group without clocking.
    dut.ui_in.value = controls(2)
    dut.uio_in.value = 0xC7
    assert await clock_pulse(dut) == 0xC7

    dut.ui_in.value = controls(6)
    await delay(100)
    assert int(dut.uo_out.value) == 0, "Unselected group retained data"

    # No new edge yet. Group 2 must still have its last sample.
    dut.ui_in.value = controls(2)
    await delay(100)
    assert int(dut.uo_out.value) == 0xC7

    # Asynchronous reset must clear the DFFs even with clk held low.
    dut.rst_n.value = 0
    await delay(100)
    assert int(dut.uo_out.value) == 0

    dut.rst_n.value = 1
    await delay(100)
    assert int(dut.uo_out.value) == 0

    # After reset, capture resumes normally.
    dut.uio_in.value = 0x2D
    assert await clock_pulse(dut) == 0x2D


# ---------------------------------------------------------------------------
# Extended regression tests: keep the original three tests above unchanged.
# All tests below use TEST_MODE=1 for active sampling, so no combinational
# oscillator needs to run inside the RTL or gate-level digital simulator.
# ---------------------------------------------------------------------------


@cocotb.test()
async def test_walking_one_and_zero_every_lane_every_group(dut):
    """Detect stuck, swapped or coupled data lanes across all twelve groups."""
    await reset(dut)

    for group in range(12):
        dut.ui_in.value = controls(group, run=1, test=1)
        for bit in range(8):
            walking_one = 1 << bit
            walking_zero = 0xFF ^ walking_one
            for pattern in (walking_one, walking_zero):
                dut.uio_in.value = pattern
                actual = await clock_pulse(dut)
                assert actual == pattern, (
                    f"Group {group}, bit {bit}, pattern 0x{pattern:02X}: "
                    f"captured 0x{actual:02X}"
                )

        for pattern in (0x00, 0xFF):
            dut.uio_in.value = pattern
            assert await clock_pulse(dut) == pattern, (
                f"Group {group}, uniform pattern 0x{pattern:02X} failed"
            )

        assert int(dut.uio_oe.value) == 0
        assert int(dut.uio_out.value) == 0


@cocotb.test()
async def test_group_mux_changes_between_sampling_edges(dut):
    """MUX is combinational; changing group does not resample any DFF."""
    await reset(dut)
    dut.ui_in.value = controls(1, run=1, test=1)
    dut.uio_in.value = 0x93
    assert await clock_pulse(dut) == 0x93

    # No new sampling edge: group 4 retains its initial zero.
    dut.ui_in.value = controls(4, run=1, test=1)
    await delay(150)
    assert int(dut.uo_out.value) == 0

    # Re-select group 1, still without a sampling edge.
    dut.ui_in.value = controls(1, run=1, test=1)
    await delay(150)
    assert int(dut.uo_out.value) == 0x93

    # Changing input data and unused bits without a clock does not alter Q.
    dut.uio_in.value = 0x6C
    for unused in range(4):
        dut.ui_in.value = controls(1, run=1, test=1, unused=unused)
        await delay(120)
        assert int(dut.uo_out.value) == 0x93, (
            f"Unused input bits affected stored sample: unused={unused}"
        )

    # One new sampling edge updates only the selected group's data; all
    # other groups receive zero by design in TEST_MODE.
    dut.ui_in.value = controls(4, run=1, test=1)
    assert await clock_pulse(dut) == 0x6C
    for other in range(12):
        dut.ui_in.value = controls(other, run=1, test=1)
        await delay(120)
        expected = 0x6C if other == 4 else 0
        assert int(dut.uo_out.value) == expected, (
            f"After sampling group 4, group {other} shows stale/nonzero data"
        )


@cocotb.test()
async def test_run_ena_and_safe_test_mode_transitions(dut):
    """Control transitions alone must not capture; inactive RUN clears at an edge.

    TEST_MODE is switched off ONLY with RUN=0 in this digital test, avoiding
    activation of the physical combinational RO feedback in an RTL simulator.
    """
    await reset(dut)
    dut.ui_in.value = controls(6, run=1, test=1)
    dut.uio_in.value = 0xA7
    assert await clock_pulse(dut) == 0xA7

    dut.ui_in.value = controls(6, run=0, test=1)
    await delay(150)
    assert int(dut.uo_out.value) == 0xA7, "RUN transition changed Q without clk"
    assert await clock_pulse(dut) == 0, "RUN=0 must clear on the next rising edge"

    # TEST_MODE=0 is safe to exercise with RUN=0 (all ROs remain disabled).
    dut.ui_in.value = controls(6, run=0, test=0)
    dut.uio_in.value = 0xFF
    await delay(150)
    assert int(dut.uo_out.value) == 0
    assert await clock_pulse(dut) == 0

    dut.ui_in.value = controls(6, run=1, test=1)
    dut.uio_in.value = 0x35
    assert await clock_pulse(dut) == 0x35

    # Global ena gates the DFFs synchronously, just like RUN.
    dut.ena.value = 0
    await delay(150)
    assert int(dut.uo_out.value) == 0x35, "ena transition changed Q without clk"
    assert await clock_pulse(dut) == 0
    dut.ena.value = 1
    assert await clock_pulse(dut) == 0x35

    # Switch TEST_MODE off at the same time as RUN; no RO is enabled.
    dut.ui_in.value = controls(6, run=0, test=0)
    await delay(150)
    assert int(dut.uo_out.value) == 0x35
    assert await clock_pulse(dut) == 0

    dut.ui_in.value = controls(6, run=1, test=1)
    dut.uio_in.value = 0xC9
    assert await clock_pulse(dut) == 0xC9
    assert int(dut.uio_oe.value) == 0
    assert int(dut.uio_out.value) == 0


@cocotb.test()
async def test_reset_during_continuous_sampling_and_recovery(dut):
    """Asynchronous reset clears without a sampling edge, including clk high."""
    await reset(dut)
    dut.ui_in.value = controls(3, run=1, test=1)
    for pattern in (0x12, 0xE7, 0x4B, 0xD4):
        dut.uio_in.value = pattern
        assert await clock_pulse(dut) == pattern

    # Reset with clk already low.
    dut.rst_n.value = 0
    await delay(150)
    assert int(dut.uo_out.value) == 0
    dut.uio_in.value = 0xFF
    assert await clock_pulse(dut) == 0, "Reset must override sampling"

    dut.rst_n.value = 1
    await delay(150)
    assert int(dut.uo_out.value) == 0
    dut.uio_in.value = 0x5D
    assert await clock_pulse(dut) == 0x5D

    # Assert reset while clk is HIGH and keep it high while releasing reset.
    dut.clk.value = 1
    await delay(150)
    dut.rst_n.value = 0
    await delay(150)
    assert int(dut.uo_out.value) == 0, "Async reset failed with clk high"
    for group in range(12):
        dut.ui_in.value = controls(group, run=1, test=1)
        await delay(120)
        assert int(dut.uo_out.value) == 0, (
            f"Reset did not clear sampling FFs in group {group}"
        )

    dut.ui_in.value = controls(3, run=1, test=1)
    dut.rst_n.value = 1
    await delay(150)
    assert int(dut.uo_out.value) == 0, "Release of reset is not a sample"
    dut.clk.value = 0
    await delay(150)
    dut.uio_in.value = 0xB2
    # Keep D stable before the clock edge. Without this setup interval the
    # gate-level model may legitimately capture the previous pattern (0x5D).
    await delay(150)
    dut.clk.value = 1
    await delay(150)
    assert int(dut.uo_out.value) == 0xB2, "Sampling did not recover after reset"
    dut.clk.value = 0
    await delay(100)


@cocotb.test()
async def test_falling_edges_do_not_sample(dut):
    """Only a rising clk edge samples the asynchronous input pattern."""
    await reset(dut)
    dut.ui_in.value = controls(0, run=1, test=1)
    dut.uio_in.value = 0xA6
    dut.clk.value = 0
    await delay(150)
    dut.clk.value = 1
    await delay(150)
    assert int(dut.uo_out.value) == 0xA6

    dut.uio_in.value = 0x3C
    await delay(150)
    assert int(dut.uo_out.value) == 0xA6, "Sample changed while clk high"
    dut.clk.value = 0
    await delay(150)
    assert int(dut.uo_out.value) == 0xA6, "Sample changed on falling edge"
    dut.clk.value = 1
    await delay(150)
    assert int(dut.uo_out.value) == 0x3C
    dut.clk.value = 0
    await delay(100)


@cocotb.test()
async def test_256_deterministic_samples_and_different_clock_intervals(dut):
    """Stress group/data selection and test several digital clock intervals.

    This checks digital capture/hold logic only. It does NOT assess RO
    oscillation, jitter accumulation, entropy or bit independence in silicon.
    """
    import random

    await reset(dut)
    rng = random.Random(0x8A8B2026)

    # Multiple groups and patterns under repeated sampling, with deterministic
    # input vectors so RTL and gate-level use identical expectations.
    for sample_index in range(256):
        group = (sample_index * 5 + sample_index // 8) % 12
        pattern = rng.randrange(256)
        dut.ui_in.value = controls(
            group, run=1, test=1, unused=(sample_index // 19) & 3
        )
        dut.uio_in.value = pattern
        actual = await clock_pulse(dut)
        assert actual == pattern, (
            f"Sample {sample_index}, group {group}: expected 0x{pattern:02X}, "
            f"got 0x{actual:02X}"
        )

        if sample_index % 32 == 0:
            # After a sample, any different group has sampled zero.
            dut.ui_in.value = controls((group + 1) % 12, run=1, test=1)
            await delay(150)
            assert int(dut.uo_out.value) == 0
            dut.ui_in.value = controls(group, run=1, test=1)
            await delay(150)
            assert int(dut.uo_out.value) == pattern

        if sample_index % 47 == 0:
            # Changing data with clk low must not update the output.
            dut.uio_in.value = pattern ^ 0xFF
            await delay(150)
            assert int(dut.uo_out.value) == pattern

    # Different low/high clock intervals; keep long settling margins for GL.
    # These are deterministic functional tests, not frequency/entropy tests.
    for low_high_ns in (150, 500, 5000, 50000):
        for group in (0, 3, 7, 8, 10, 11):
            pattern = rng.randrange(256)
            dut.clk.value = 0
            dut.ui_in.value = controls(group, run=1, test=1)
            dut.uio_in.value = pattern
            await delay(low_high_ns)
            dut.clk.value = 1
            await delay(low_high_ns)
            actual = int(dut.uo_out.value)
            assert actual == pattern, (
                f"Half-period {low_high_ns}ns, group {group}: "
                f"expected 0x{pattern:02X}, got 0x{actual:02X}"
            )
            dut.clk.value = 0
            await delay(100)

    assert int(dut.uio_oe.value) == 0
    assert int(dut.uio_out.value) == 0


@cocotb.test()
async def test_group_high_bit_selection_and_separation(dut):
    """Verify ui_in[5] chooses groups 8..11, not lower group aliases."""
    await reset(dut)
    dut.ui_in.value = controls(0)
    dut.uio_in.value = 0x55
    assert await clock_pulse(dut) == 0x55

    # Group 8 has the same low three selection bits, but must be different.
    dut.ui_in.value = controls(8)
    await delay(150)
    assert int(dut.uo_out.value) == 0, "Group 8 incorrectly aliases group 0"
    dut.uio_in.value = 0xA6
    assert await clock_pulse(dut) == 0xA6
    dut.ui_in.value = controls(0)
    await delay(150)
    assert int(dut.uo_out.value) == 0, "Group 0 failed to clear on group-8 sampling"
    dut.ui_in.value = controls(8)
    await delay(150)
    assert int(dut.uo_out.value) == 0xA6

    # Also exercise the uppermost group and high/low bank separation.
    dut.ui_in.value = controls(11)
    dut.uio_in.value = 0x3C
    assert await clock_pulse(dut) == 0x3C
    dut.ui_in.value = controls(3)
    await delay(150)
    assert int(dut.uo_out.value) == 0, "Group 11 incorrectly aliases group 3"
    dut.ui_in.value = controls(11)
    await delay(150)
    assert int(dut.uo_out.value) == 0x3C


@cocotb.test()
async def test_invalid_group_codes_are_safe_and_do_not_alias(dut):
    """Codes 12..15 have no RO group: always drive a defined zero byte."""
    await reset(dut)

    # Capture known values in two valid groups, then test invalid codes.
    dut.ui_in.value = controls(8, run=1, test=1)
    dut.uio_in.value = 0xA6
    assert await clock_pulse(dut) == 0xA6
    dut.ui_in.value = controls(11, run=1, test=1)
    dut.uio_in.value = 0x5C
    assert await clock_pulse(dut) == 0x5C

    for group in range(12, 16):
        dut.ui_in.value = controls(group, run=1, test=1)
        dut.uio_in.value = 0xFF
        await delay(150)
        assert int(dut.uo_out.value) == 0, (
            f"Invalid group {group} showed a nonzero byte before clk"
        )
        assert await clock_pulse(dut) == 0, (
            f"Invalid group {group} gave a nonzero byte after sampling"
        )
        dut.uio_in.value = 0x00
        await delay(150)
        assert int(dut.uo_out.value) == 0
        assert int(dut.uio_oe.value) == 0
        assert int(dut.uio_out.value) == 0

    # No unintended alias: all real groups were clocked with zero during
    # the invalid selection in digital TEST_MODE.
    for group in (0, 3, 8, 11):
        dut.ui_in.value = controls(group, run=1, test=1)
        await delay(150)
        assert int(dut.uo_out.value) == 0, (
            f"Invalid group incorrectly aliased valid group {group}"
        )
    dut.ui_in.value = controls(11, run=1, test=1)
    dut.uio_in.value = 0xB2
    assert await clock_pulse(dut) == 0xB2
