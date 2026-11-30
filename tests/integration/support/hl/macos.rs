use std::{io, mem::MaybeUninit, process::Child, time::Duration};

/// Returns the CPU time `child` has used so far, in user and system mode together.
pub fn cpu_time(child: &Child) -> Duration {
    let pid = child.id() as libc::pid_t;
    let mut usage = MaybeUninit::<libc::rusage_info_v0>::uninit();
    // SAFETY: The buffer is writable and matches the size and alignment for RUSAGE_INFO_V0.
    let result = unsafe { libc::proc_pid_rusage(pid, libc::RUSAGE_INFO_V0, usage.as_mut_ptr().cast()) };
    if result != 0 {
        panic!(
            "failed to query CPU time for child PID {pid}: {}",
            io::Error::last_os_error()
        );
    }
    // SAFETY: A successful query initializes the resource usage record.
    let usage = unsafe { usage.assume_init() };

    #[expect(deprecated, reason = "reuse libc's Mach bindings in this test helper")]
    let (numerator, denominator) = {
        let mut timebase = MaybeUninit::<libc::mach_timebase_info_data_t>::uninit();
        // SAFETY: The buffer is writable and has the layout required by mach_timebase_info.
        let result = unsafe { libc::mach_timebase_info(timebase.as_mut_ptr()) };
        assert_eq!(result, libc::KERN_SUCCESS, "failed to query the Mach timebase");
        // SAFETY: A successful query initializes the timebase.
        let timebase = unsafe { timebase.assume_init() };
        (timebase.numer, timebase.denom)
    };

    // The resource usage record reports CPU time in Mach ticks.
    let ticks = u128::from(usage.ri_user_time) + u128::from(usage.ri_system_time);
    let nanos = ticks * u128::from(numerator) / u128::from(denominator);
    Duration::from_nanos(nanos.try_into().expect("child CPU time exceeds the nanosecond range"))
}
