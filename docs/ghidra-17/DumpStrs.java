import ghidra.app.script.GhidraScript;
import ghidra.app.decompiler.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.address.*;
import ghidra.program.model.symbol.*;
import ghidra.program.model.mem.*;
import java.io.*;
import java.util.*;

public class DumpStrs extends GhidraScript {
    DecompInterface dec;
    PrintWriter out;
    Set<Function> dumped = new LinkedHashSet<>();

    void dumpFuncsAt(Address target, String why) {
        java.util.List<Address> probe = new ArrayList<>();
        probe.add(target);
        // descriptor: look for 8-byte little-endian pointer to target in memory
        Memory mem = currentProgram.getMemory();
        byte[] needle = new byte[8];
        long v = target.getOffset();
        for (int i = 0; i < 8; i++) needle[i] = (byte)((v >>> (8*i)) & 0xff);
        for (MemoryBlock b : mem.getBlocks()) {
            if (!b.isInitialized() || !b.isLoaded() || b.getSize() > 64*1024*1024) continue;
            try {
                byte[] buf = new byte[(int)b.getSize()];
                b.getBytes(b.getStart(), buf);
                for (int off = 0; off <= buf.length - 8; off++) {
                    if (buf[off]==needle[0] && buf[off+1]==needle[1] && buf[off+2]==needle[2] && buf[off+3]==needle[3]
                        && buf[off+4]==needle[4] && buf[off+5]==needle[5] && buf[off+6]==needle[6] && buf[off+7]==needle[7]) {
                        probe.add(b.getStart().add(off));
                    }
                }
            } catch (Exception e) {}
        }
        for (Address a : probe) {
            java.util.Iterator<Reference> itr = currentProgram.getReferenceManager().getReferencesTo(a);
            while (itr.hasNext()) {
                Reference r = itr.next();
                Function f = getFunctionContaining(r.getFromAddress());
                if (f == null) continue;
                if (dumped.contains(f)) continue;
                dumped.add(f);
                println("HIT [" + why + "] " + f.getName() + " @ " + f.getEntryPoint() + " from " + r.getFromAddress());
                out.println("\n// ===== " + f.getName() + " @ " + f.getEntryPoint() + " (" + why + ") =====");
                try {
                    DecompileResults res = dec.decompileFunction(f, 90, monitor);
                    if (res != null && res.decompileCompleted()) out.println(res.getDecompiledFunction().getC());
                    else out.println("// decompile failed");
                } catch (Exception e) { out.println("// exception " + e); }
            }
        }
    }

    public void run() throws Exception {
        String outPath = System.getenv("DUMP_OUT");
        if (outPath == null) outPath = "/tmp/ghidra_dump2.c";
        String spec = System.getenv("DUMP_VAS"); // "0x1804a63c8:WinChannelService||..."
        out = new PrintWriter(new BufferedWriter(new FileWriter(outPath)));
        dec = new DecompInterface();
        dec.toggleCCode(true);
        dec.toggleSyntaxTree(true);
        dec.openProgram(currentProgram);
        for (String item : spec.split("\\|\\|")) {
            String[] p = item.split(":", 2);
            long va = Long.parseUnsignedLong(p[0].replace("0x",""), 16);
            dumpFuncsAt(toAddr(va), p[1]);
        }
        out.close();
        println("functions decompiled: " + dumped.size());
    }
}
