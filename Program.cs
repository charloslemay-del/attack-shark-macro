// C# port of macro.py. Kept to C# 5 so it builds with the csc.exe that ships with Windows:
//   C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /nologo /optimize /win32manifest:app.manifest /out:AttackSharkMacro.exe Program.cs
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Threading;

class AttackSharkMacro
{
    const int VK_LBUTTON = 0x01;
    const int VK_RBUTTON = 0x02;
    const int VK_CAPITAL = 0x14;
    const int VK_F5 = 0x74, VK_F6 = 0x75, VK_F7 = 0x76, VK_F8 = 0x77;
    const int VK_F9 = 0x78, VK_F10 = 0x79, VK_F11 = 0x7A, VK_F12 = 0x7B;

    const uint INPUT_MOUSE = 0;
    const uint MOUSEEVENTF_MOVE = 0x0001;

    const uint CREATE_WAITABLE_TIMER_MANUAL_RESET = 0x00000001;
    const uint CREATE_WAITABLE_TIMER_HIGH_RESOLUTION = 0x00000002;
    const uint TIMER_ALL_ACCESS = 0x1F0003;

    // Hard safety: never move more than this many pixels in a single step.
    const int MAX_STEP = 3;

    // Defaults (same as macro.py: ~0.5px every 100ms = ~5px/sec).
    const double DEFAULT_PULL_X = -0.25;
    const double DEFAULT_PULL_Y = 0.5;
    const double DEFAULT_STEP_MS = 100.0;
    const double MIN_STEP_MS = 10.0;
    const double MAX_STEP_MS = 1000.0;

    [StructLayout(LayoutKind.Sequential)]
    struct MOUSEINPUT
    {
        public int dx;
        public int dy;
        public uint mouseData;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct KEYBDINPUT
    {
        public ushort wVk;
        public ushort wScan;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    // Union sized like the native one (MOUSEINPUT is the largest member).
    [StructLayout(LayoutKind.Explicit)]
    struct INPUT_UNION
    {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct INPUT
    {
        public uint type;
        public INPUT_UNION u;
    }

    [DllImport("user32.dll", SetLastError = true)]
    static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

    [DllImport("user32.dll")]
    static extern short GetAsyncKeyState(int vKey);

    [DllImport("user32.dll")]
    static extern short GetKeyState(int nVirtKey);

    [DllImport("winmm.dll")]
    static extern uint timeBeginPeriod(uint uPeriod);

    [DllImport("winmm.dll")]
    static extern uint timeEndPeriod(uint uPeriod);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern IntPtr CreateWaitableTimerEx(IntPtr lpTimerAttributes, string lpTimerName, uint dwFlags, uint dwDesiredAccess);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetWaitableTimer(IntPtr hTimer, ref long pDueTime, int lPeriod, IntPtr pfnCompletionRoutine, IntPtr lpArgToCompletionRoutine, bool fResume);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern uint WaitForSingleObject(IntPtr hHandle, uint dwMilliseconds);

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool CloseHandle(IntPtr hObject);

    static readonly int inputSize = Marshal.SizeOf(typeof(INPUT));
    static readonly INPUT[] singleInput = new INPUT[1];
    static IntPtr highResTimer = IntPtr.Zero;
    static readonly Random random = new Random();

    static bool IsAdmin()
    {
        try
        {
            using (WindowsIdentity id = WindowsIdentity.GetCurrent())
                return new WindowsPrincipal(id).IsInRole(WindowsBuiltInRole.Administrator);
        }
        catch { return false; }
    }

    static bool IsPressed(int vk) { return (GetAsyncKeyState(vk) & 0x8000) != 0; }
    static bool IsCapsLockOn() { return (GetKeyState(VK_CAPITAL) & 0x0001) != 0; }

    static int Clamp(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }

    static void MoveRel(int dx, int dy)
    {
        if (dx == 0 && dy == 0) return;
        // Safety clamp so a bug or bad setting can never fling the view.
        dx = Clamp(dx, -MAX_STEP, MAX_STEP);
        dy = Clamp(dy, -MAX_STEP, MAX_STEP);
        singleInput[0].type = INPUT_MOUSE;
        singleInput[0].u.mi.dx = dx;
        singleInput[0].u.mi.dy = dy;
        singleInput[0].u.mi.mouseData = 0;
        singleInput[0].u.mi.dwFlags = MOUSEEVENTF_MOVE;
        singleInput[0].u.mi.time = 0;
        singleInput[0].u.mi.dwExtraInfo = IntPtr.Zero;
        if (SendInput(1, singleInput, inputSize) == 0)
            throw new UnauthorizedAccessException("SendInput blocked (Windows error " + Marshal.GetLastWin32Error() + ")");
    }

    // Sleep for the given number of MILLISECONDS.
    static void PreciseSleep(double ms)
    {
        long target = Stopwatch.GetTimestamp() + (long)(ms * Stopwatch.Frequency / 1000.0);
        if (highResTimer != IntPtr.Zero && ms >= 2.0)
        {
            long due = -(long)((ms - 0.6) * 10000);
            if (due < 0 && SetWaitableTimer(highResTimer, ref due, 0, IntPtr.Zero, IntPtr.Zero, false))
                WaitForSingleObject(highResTimer, (uint)ms + 100);
        }
        while (Stopwatch.GetTimestamp() < target) { }
    }

    static double Round2(double v) { return Math.Round(v, 2); }

    static void PrintSettings(double pullX, double pullY, bool jitter, double stepMs)
    {
        double rateX = pullX * (1000.0 / stepMs);
        double rateY = pullY * (1000.0 / stepMs);
        Console.WriteLine(string.Format(
            "[Settings: X={0} | Y={1:0.00} | Step={2:0}ms | ~{3}/{4} px/s | Jitter={5}]",
            pullX.ToString("+0.00;-0.00;+0.00"), pullY, stepMs,
            rateX.ToString("+0.0;-0.0;+0.0"), rateY.ToString("+0.0;-0.0;+0.0"),
            jitter ? "ON" : "OFF"));
    }

    // Edge-detect a key: true once per press.
    static bool Edge(int vk, ref bool wasDown)
    {
        bool now = IsPressed(vk);
        bool fired = now && !wasDown;
        wasDown = now;
        return fired;
    }

    static volatile bool stop = false;

    static void Main()
    {
        bool createdNew;
        using (Mutex mutex = new Mutex(true, "AttackSharkMacro_SingleInstance", out createdNew))
        {
            if (!createdNew)
            {
                Console.WriteLine("Attack Shark Macro is already running! Close the other window first.");
                Thread.Sleep(2500);
                return;
            }

            Console.CancelKeyPress += delegate(object s, ConsoleCancelEventArgs e) { e.Cancel = true; stop = true; };
            try { Process.GetCurrentProcess().PriorityClass = ProcessPriorityClass.High; } catch { }
            timeBeginPeriod(1);
            highResTimer = CreateWaitableTimerEx(IntPtr.Zero, null,
                CREATE_WAITABLE_TIMER_MANUAL_RESET | CREATE_WAITABLE_TIMER_HIGH_RESOLUTION, TIMER_ALL_ACCESS);

            double pullX = DEFAULT_PULL_X, pullY = DEFAULT_PULL_Y, stepMs = DEFAULT_STEP_MS;
            bool jitter = false;
            double accX = 0, accY = 0;
            int jitterTicks = 0;
            bool f5 = false, f6 = false, f7 = false, f8 = false, f9 = false, f10 = false, f11 = false, f12 = false;
            bool? lastCaps = null;
            bool warned = false;

            Console.Title = "Attack Shark Macro";
            Console.WriteLine("Attack Shark Macro active | Admin: " + (IsAdmin() ? "YES" : "NO"));
            Console.WriteLine("Toggle Caps Lock ON, then hold Right Click + Left Click.");
            Console.WriteLine("Controls:");
            Console.WriteLine("  F7 / F8   = Vertical pull weaker / stronger (Y, 0.25 steps)");
            Console.WriteLine("  F9 / F10  = Horizontal pull left / right (X, 0.25 steps)");
            Console.WriteLine("  F11 / F12 = Pull slower / faster (step interval, 10ms steps)");
            Console.WriteLine("  F6        = Toggle horizontal jitter ON/OFF");
            Console.WriteLine("  F5        = Reset to defaults");
            PrintSettings(pullX, pullY, jitter, stepMs);
            Console.WriteLine("Close this window or press Ctrl+C to stop.\n");

            try
            {
                while (!stop)
                {
                    if (Edge(VK_F5, ref f5))
                    {
                        pullX = DEFAULT_PULL_X; pullY = DEFAULT_PULL_Y; stepMs = DEFAULT_STEP_MS; jitter = false;
                        accX = accY = 0;
                        PrintSettings(pullX, pullY, jitter, stepMs);
                    }
                    if (Edge(VK_F6, ref f6))
                    {
                        jitter = !jitter;
                        PrintSettings(pullX, pullY, jitter, stepMs);
                    }
                    if (Edge(VK_F7, ref f7) && pullY > 0)
                    {
                        pullY = Round2(Math.Max(0.0, pullY - 0.25));
                        PrintSettings(pullX, pullY, jitter, stepMs);
                    }
                    if (Edge(VK_F8, ref f8) && pullY < 10)
                    {
                        pullY = Round2(Math.Min(10.0, pullY + 0.25));
                        PrintSettings(pullX, pullY, jitter, stepMs);
                    }
                    if (Edge(VK_F9, ref f9) && pullX > -10)
                    {
                        pullX = Round2(Math.Max(-10.0, pullX - 0.25));
                        PrintSettings(pullX, pullY, jitter, stepMs);
                    }
                    if (Edge(VK_F10, ref f10) && pullX < 10)
                    {
                        pullX = Round2(Math.Min(10.0, pullX + 0.25));
                        PrintSettings(pullX, pullY, jitter, stepMs);
                    }
                    if (Edge(VK_F11, ref f11) && stepMs < MAX_STEP_MS)
                    {
                        stepMs = Math.Min(MAX_STEP_MS, stepMs + 10.0);
                        PrintSettings(pullX, pullY, jitter, stepMs);
                    }
                    if (Edge(VK_F12, ref f12) && stepMs > MIN_STEP_MS)
                    {
                        stepMs = Math.Max(MIN_STEP_MS, stepMs - 10.0);
                        PrintSettings(pullX, pullY, jitter, stepMs);
                    }

                    bool caps = IsCapsLockOn();
                    if (lastCaps != caps)
                    {
                        Console.WriteLine(caps ? "[Caps Lock: ON - Armed]" : "[Caps Lock: OFF - Standby]");
                        lastCaps = caps;
                        warned = false;
                    }

                    if (caps && IsPressed(VK_RBUTTON) && IsPressed(VK_LBUTTON))
                    {
                        try
                        {
                            PreciseSleep(stepMs);
                            // Let go during the wait? Then don't move.
                            if (!(IsPressed(VK_RBUTTON) && IsPressed(VK_LBUTTON))) continue;
                            // Accumulate fractional pull so sub-1 strengths still work.
                            accX += pullX;
                            accY += pullY;
                            int sx = (int)accX;  // truncates toward zero, like Python int()
                            int sy = (int)accY;
                            accX -= sx;
                            accY -= sy;
                            if (jitter)
                            {
                                jitterTicks++;
                                if (jitterTicks >= random.Next(5, 16))
                                {
                                    jitterTicks = 0;
                                    sx += random.Next(2) == 0 ? -1 : 1;
                                }
                            }
                            MoveRel(sx, sy);
                            warned = false;
                        }
                        catch (UnauthorizedAccessException ex)
                        {
                            if (!warned)
                            {
                                Console.WriteLine("[ERROR] " + ex.Message);
                                warned = true;
                            }
                            Thread.Sleep(50);
                        }
                    }
                    else
                    {
                        accX = accY = 0;
                        jitterTicks = 0;
                        Thread.Sleep(caps ? 4 : 15);
                    }
                }
                Console.WriteLine("\nMacro stopped.");
            }
            finally
            {
                if (highResTimer != IntPtr.Zero) CloseHandle(highResTimer);
                timeEndPeriod(1);
            }
        }
    }
}
