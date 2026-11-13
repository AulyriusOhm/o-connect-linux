// Ghidra headless helper: list callers of a symbol (import thunk or function) and decompile them.
//   Callers.java <outDir> <nameRegex> [<nameRegex> ...]
// For each function whose name matches (case-insensitive), prints its callers
// (address, name, file-if-known) and decompiles the 1st-level callers too.
//@category OConnect
import java.io.File;
import java.io.PrintWriter;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.listing.Function;
import ghidra.program.model.listing.FunctionIterator;
import ghidra.program.model.listing.FunctionManager;
import ghidra.program.model.symbol.Reference;

public class Callers extends GhidraScript {

    private DecompInterface dec;

    private void dump(Function f, File outDir) {
        if (f == null) return;
        try {
            DecompileResults r = dec.decompileFunction(f, 90, monitor);
            if (r == null || !r.decompileCompleted()) {
                println("  decompile failed: " + f.getName());
                return;
            }
            String safe = f.getName().replaceAll("[^A-Za-z0-9_.]", "_");
            File out = new File(outDir, safe + "__" + f.getEntryPoint() + ".c");
            PrintWriter pw = new PrintWriter(out, "UTF-8");
            pw.println("/* " + currentProgram.getName() + " : " + f.getName() + " @ "
                    + f.getEntryPoint() + " */");
            pw.print(r.getDecompiledFunction().getC());
            pw.close();
        } catch (Exception e) {
            println("  err " + e);
        }
    }

    @Override
    public void run() throws Exception {
        String[] args = getScriptArgs();
        File outDir = new File(args[0]);
        outDir.mkdirs();
        dec = new DecompInterface();
        dec.toggleCCode(true);
        dec.openProgram(currentProgram);
        FunctionManager fm = currentProgram.getFunctionManager();
        for (int a = 1; a < args.length; a++) {
            Pattern p = Pattern.compile(args[a], Pattern.CASE_INSENSITIVE);
            FunctionIterator it = fm.getFunctions(true);
            while (it.hasNext()) {
                Function f = it.next();
                if (!p.matcher(f.getName()).find()) continue;
                println("TARGET " + f.getName() + " @ " + f.getEntryPoint());
                Set<Function> callers = new LinkedHashSet<>();
                for (Reference ref : getReferencesTo(f.getEntryPoint())) {
                    Function cf = fm.getFunctionContaining(ref.getFromAddress());
                    if (cf != null) callers.add(cf);
                }
                for (Function cf : callers) {
                    println("  caller " + cf.getName() + " @ " + cf.getEntryPoint()
                            + "  (file " + cf.getParentNamespace().getName() + ")");
                    dump(cf, outDir);
                }
            }
        }
        dec.dispose();
        println("DONE");
    }
}
