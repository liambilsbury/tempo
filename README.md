# Tempo

Tempo runs a real-time control loop in a KVM guest and measures how much of the runtime lost to the hypervisor is visible to the guest. In a nested guest, steal time failed to account for about 40% of that loss.

Losing runtime can cause the loop to miss its deadlines. To reduce these misses, Tempo's [imprecise-computation scheduler](src/pipeline/) lowers the precision of a frame when it might miss its deadline. Since steal time does not show all of the lost runtime, the scheduler relies on the execution time of the loop instead. Under CPU load, it reduced deadline misses by about a factor of 4.5, at a small cost in control accuracy.

The control loop runs at 1 kHz. Four processes (sensor, compute, actuator, and telemetry) pass each frame through [ImageStreamIO](https://github.com/milk-org/ImageStreamIO) shared memory. A frame misses its deadline when the actuator receives it more than one period after the sensor timestamp.

### How measurements are done

The loop runs on the host (L0), in a KVM guest (L1), or in a nested KVM guest (L2). An injector adds IPIs, TLB shootdowns, cache pressure, or CPU load from L0, or from L1 when the loop is nested. Each condition is compared with a control run.

Each run records the guest's steal time (`/proc/stat`, or in ns from `tempo_steal`) and the IPIs and VM exits counted at the injecting level.

### On Android

Tempo can run the loop as an [Android app](src/android/app/) on a VM booted with [Rhizo](https://github.com/liambilsbury/rhizo), with the CPU load injected inside the VM or on L0.

<!-- results-section begin -->
## Results

<img src="figures/steal.png" width="640" alt="Steal time against run_delay, and run_delay against the guest runtime lost, per round">

**Figure 1.** Steal time in a nested KVM guest under IPIs, TLB shootdowns, and CPU load.

- (a) Steal time / vCPU run_delay.
- (b) vCPU run_delay / guest runtime lost to the hypervisor.

Steal time matched vCPU run_delay (median ratio 1.00). However, run_delay accounted for a median of 60% of the guest runtime lost to the hypervisor, leaving about 40% unaccounted for.

In TLB (q), the target cores read the shared pages at a fixed rate instead of continuously.

<img src="figures/imprecise-computation.png" width="640" alt="Deadline misses and control accuracy per round, 100% and the imprecise-computation scheduler">

**Figure 2.** Deadline misses and control accuracy in a nested KVM guest under CPU load.

- (a) Deadline miss ratio per round, at full precision (100%) and with the scheduler.
- (b) Relative command error per round.

With a fixed margin of T/10, the scheduler reduced deadline misses by about a factor of 4.5 (16 of 16 rounds, p = 3.1e-05), at a small cost in control accuracy (median relative command error 0.0071).

Figures 1 and 2 were measured on an Intel Core i9-13950HX with the `steal-gap` and `imprecise-computation` batches of [nested.sh](benchmark/batches/nested.sh).

<img src="figures/levels.png" width="640" alt="p99.9 latency and steal time against control for IPIs, TLB shootdowns, cache pressure and CPU load at L0, L1 and L2">

**Figure 3.** Interference at L0, L1, and L2.

- (a) p99.9 latency / control.
- (b) Steal time above control.

The CPU load had a duty cycle of 44% (10% at L2).

<img src="figures/misses.png" width="640" alt="Deadline miss ratio against the duty cycle of the CPU load for each policy at L1 and L2">

**Figure 4.** Deadline misses under CPU load.

| Median ratio (duty cycle) | L1, 44% | L2, 30% |
|---|---|---|
| Deadline misses, measured margin / 100% | 0 (6/6, p = 0.031) | 0.05 (6/6, p = 0.031) |
| Deadline misses, fixed margin / 100% | 0 (6/6, p = 0.031) | 0.92 (6/6, p = 0.031) |

100% and 12.5% are fixed workloads, as a fraction of the full computation. "6/6" means the ratio was below 1 in 6 of 6 rounds.

Figure 4 tests the scheduler on a different machine from Figure 2, with the fixed margin and with a margin measured from earlier frames. At L2 with a 30% duty cycle, the fixed margin only reduced deadline misses to 0.92 of the baseline, while the measured margin reduced them to 0.05.

At L1 with a 44% duty cycle, p99.9 latency with the PREEMPT_RT guest kernel was a median of 1.04 times that with the non-RT kernel (lower in 1 of 6 rounds, p = 0.22).

Figures 3 and 4 were measured on an AMD Ryzen 9 9950X with L0 kernel `7.3.3-1-cachyos`.
<!-- results-section end -->

## Build

```bash
bash tools/fetch/dependencies.sh  # -> third_party/ImageStreamIO/
make                              # -> build/pipeline build/inject build/irq_trigger
bash tools/build/guest_kernel.sh  # -> build/kernel-rt/
bash tools/build/make_image.sh    # -> build/l2-initramfs.cpio.gz
bash benchmark/vm/make.sh         # -> build/vm/l1.qcow2
make android-app NDK=... SDK=...  # -> build/android/tempo-loop.apk
```

## Usage

```bash
benchmark/run/experiment.sh --label control --inject none --pin 8,9,10,11  # -> results/experiments/control/
python3 benchmark/run/paired.py --condition control:none --condition cpu80:cpu-load:80 --out rounds.json  # -> rounds.json
```

## References

- J. W. S. Liu et al., "Imprecise computations," Proc. IEEE, 1994.
- Z. Deng et al., "[Interference-free operating system: A 6 years' experience in mitigating cross-core interference in Linux](https://arxiv.org/abs/2412.18104)," RTSS, 2024.
- Z. Zhou et al., "[Towards deterministic sub-0.5 us response on Linux through interrupt isolation](https://arxiv.org/abs/2509.03855)," 2025.

## License

`src/guest/tempo_steal.c` is GPL-2.0, see `LICENSES/GPL-2.0.txt`.
