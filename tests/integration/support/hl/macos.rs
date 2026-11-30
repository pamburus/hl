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
    Duration::from_nanos(usage.ri_user_time + usage.ri_system_time)
}
