import java.io.*;
import java.lang.reflect.*;
import java.util.*;
import net.bytebuddy.agent.ByteBuddyAgent;
import me.zed_0xff.zombie_buddy.PatchEngine;

/** Run with the installed game's JVM, Viewpoint, ZombieBuddy and the companion JAR. */
public final class KnoxMapTerrainSmoke {
    private static void setField(Class<?> type, String field, Object value) throws Exception {
        Field f = type.getDeclaredField(field);
        f.setAccessible(true);
        f.set(null, value);
    }

    public static void main(String[] args) throws Exception {
        File map = new File(args[0]);
        File cache = new File(args[1]);
        cache.mkdirs();
        Class<?> loader = Class.forName("me.zed_0xff.zombie_buddy.Loader");
        setField(loader, "g_instrumentation", ByteBuddyAgent.install());
        setField(loader, "g_verbosity", 1);
        PatchEngine.applyPatches("viewpoint.terrain", ClassLoader.getSystemClassLoader());

        Class<?> relief = Class.forName("viewpoint.far.Relief");
        Method want = relief.getDeclaredMethod("want", String.class);
        want.setAccessible(true);
        want.invoke(null, map.getAbsolutePath());
        Field active = relief.getDeclaredField("map");
        active.setAccessible(true);
        if (!map.getAbsolutePath().equals(active.get(null))) throw new AssertionError("Standalone relief source not selected");

        List<File> headers = Arrays.stream(Objects.requireNonNull(map.listFiles()))
                .filter(f -> f.getName().endsWith(".lotheader")).toList();
        if (args.length > 3) {
            File vanilla = new File(args[3]);
            headers = new ArrayList<>(headers);
            headers.addAll(Arrays.stream(Objects.requireNonNull(vanilla.listFiles()))
                    .filter(f -> f.getName().endsWith(".lotheader")).toList());
            map = vanilla;
        }
        Class<?> dataClass = Class.forName("viewpoint.far.ReliefData");
        Method read = dataClass.getDeclaredMethod("read", String.class, List.class, File.class);
        read.setAccessible(true);
        Object data = read.invoke(null, map.getAbsolutePath(), headers, cache);
        Class<?> settings = Class.forName("viewpoint.far.ReliefSettings");
        Field setting = settings.getDeclaredField("HEIGHT");
        setting.setAccessible(true);
        Object knob = setting.get(null);
        Method get = knob.getClass().getMethod("get");
        float normal = (float)get.invoke(knob);
        viewpoint.terrain.Bridge.enterFrame();
        float scaled = (float)get.invoke(knob);
        viewpoint.terrain.Bridge.leaveFrame();
        if (scaled != normal * 2 || (float)get.invoke(knob) != normal)
            throw new AssertionError("Unexpected Viewpoint height multiplier");
        System.out.println("Height control: " + normal + " -> " + scaled + " -> " + get.invoke(knob));
        Field grid = dataClass.getDeclaredField("grid");
        grid.setAccessible(true);
        Object field = grid.get(data);
        Class<?> type = field.getClass();
        int width = ((Number)type.getMethod("width").invoke(field)).intValue();
        int height = ((Number)type.getMethod("height").invoke(field)).intValue();
        short[] samples = (short[])type.getMethod("ground").invoke(field);
        int low = 65535, high = 0;
        for (short value : samples) {
            int n = Short.toUnsignedInt(value);
            low = Math.min(low, n);
            high = Math.max(high, n);
        }
        int expectedWidth, expectedHeight;
        try (DataInputStream in = new DataInputStream(new FileInputStream(new File(args[0], "viewpoint-heights.bin")))) {
            if (in.readInt() != 0x4b4d4831) throw new AssertionError("Missing KMH1 data");
            int ox = in.readInt(), oy = in.readInt(), w = in.readInt(), h = in.readInt();
            expectedWidth = (ox + w + 3) / 4 + 1;
            expectedHeight = (oy + h + 3) / 4 + 1;
        }
        if (width != expectedWidth || height != expectedHeight || high - low < 100) {
            throw new AssertionError("Custom terrain is missing or unexpectedly flat");
        }
        System.out.printf("ZombieBuddy/Viewpoint fitted %dx%d nodes; %.2f–%.2f m%n",
                          width, height, low / 100.0, high / 100.0);
        if (args.length > 2) {
            try (DataOutputStream out = new DataOutputStream(new BufferedOutputStream(new FileOutputStream(args[2])))) {
                out.writeInt(width);
                out.writeInt(height);
                for (short value : samples) out.writeShort(value);
            }
        }
    }
}
