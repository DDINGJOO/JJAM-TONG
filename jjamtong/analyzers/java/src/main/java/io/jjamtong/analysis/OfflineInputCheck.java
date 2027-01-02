package io.jjamtong.analysis;

import static javassist.bytecode.ConstPool.*;
import static javassist.bytecode.Opcode.*;

import com.ibm.wala.shrike.shrikeCT.ClassReader;
import com.ibm.wala.shrike.shrikeCT.ClassReader.AttrIterator;
import com.ibm.wala.shrike.shrikeCT.InvalidClassFileException;
import java.io.ByteArrayInputStream;
import java.io.DataInputStream;
import java.io.IOException;
import java.nio.file.Path;
import java.util.BitSet;
import java.util.zip.ZipFile;
import javassist.bytecode.AccessFlag;
import javassist.bytecode.BadBytecode;
import javassist.bytecode.ClassFile;
import javassist.bytecode.CodeAttribute;
import javassist.bytecode.CodeIterator;
import javassist.bytecode.ConstPool;
import javassist.bytecode.Descriptor;

/** Checks every class in the bounded plain-JAR snapshot before an adapter can skip it. */
final class OfflineInputCheck {
    private OfflineInputCheck() { }

    static void validateClasses(Path artifact) throws IOException, UnsupportedInput {
        // AnalysisInput.open has already bounded each class and the total decoded size.
        try (var archive = new ZipFile(artifact.toFile())) {
            var entries = archive.entries();
            while (entries.hasMoreElements()) {
                var entry = entries.nextElement();
                if (entry.isDirectory() || !entry.getName().endsWith(".class")) continue;
                byte[] bytes;
                try (var stream = archive.getInputStream(entry)) {
                    bytes = stream.readAllBytes();
                }
                validateClass(entry.getName(), bytes);
            }
        }
    }

    private static void validateClass(String entry, byte[] bytes) throws UnsupportedInput {
        try (var stream = new DataInputStream(new ByteArrayInputStream(bytes))) {
            // Check bounds before Javassist allocates arrays from attribute lengths.
            var layout = new ClassReader(bytes);
            String internalName = layout.getName();
            if (internalName == null || internalName.indexOf('.') >= 0 || internalName.indexOf(';') >= 0
                    || internalName.indexOf('[') >= 0 || !entry.equals(internalName + ".class")) {
                throw new UnsupportedInput("customer class file name does not match its JAR entry");
            }
            validateAttributeBounds(layout);
            var parsed = new ClassFile(stream);
            if (stream.read() != -1) throw new IOException("trailing class data");
            for (var method : parsed.getMethods()) {
                var code = method.getCodeAttribute();
                if (code != null) validateInstructions(code, parsed.getMajorVersion());
            }
        } catch (IOException | InvalidClassFileException | BadBytecode | RuntimeException malformed) {
            throw new UnsupportedInput("invalid customer class file structure");
        }
    }

    private static void validateAttributeBounds(ClassReader layout) throws IOException, InvalidClassFileException {
        var attributes = new AttrIterator();
        layout.initClassAttributeIterator(attributes);
        validateAttributes(attributes, false);
        for (int field = 0; field < layout.getFieldCount(); field++) {
            layout.initFieldAttributeIterator(field, attributes);
            validateAttributes(attributes, false);
        }
        for (int method = 0; method < layout.getMethodCount(); method++) {
            layout.initMethodAttributeIterator(method, attributes);
            boolean shouldHaveCode = (layout.getMethodAccessFlags(method) & (AccessFlag.ABSTRACT | AccessFlag.NATIVE)) == 0;
            if (validateAttributes(attributes, shouldHaveCode) != shouldHaveCode) {
                throw new IOException("concrete method is missing its Code attribute");
            }
        }
    }

    private static boolean validateAttributes(AttrIterator attributes, boolean codeAllowed)
            throws IOException, InvalidClassFileException {
        boolean hasCode = false;
        for (; attributes.isValid(); attributes.advance()) {
            var layout = attributes.getClassReader();
            byte[] bytes = layout.getBytes();
            int start = attributes.getDataOffset(), length = attributes.getDataSize();
            if (start < 0 || length < 0 || length > bytes.length - start) throw new IOException("invalid attribute length");
            if (CodeAttribute.tag.equals(attributes.getName())) {
                if (!codeAllowed || hasCode) throw new IOException("unexpected Code attribute");
                try (var code = new DataInputStream(new ByteArrayInputStream(bytes, start, length))) {
                    validateCodeBounds(layout, code);
                }
                hasCode = true;
            }
        }
        return hasCode;
    }

    private static void validateCodeBounds(ClassReader layout, DataInputStream code)
            throws IOException, InvalidClassFileException {
        code.skipNBytes(4); // max_stack and max_locals
        int codeLength = code.readInt();
        if (codeLength <= 0 || codeLength > 65_535) throw new IOException("invalid bytecode length");
        code.skipNBytes(codeLength);
        code.skipNBytes(8L * code.readUnsignedShort()); // exception table
        int attributes = code.readUnsignedShort();
        for (int i = 0; i < attributes; i++) {
            String name = layout.getCP().getCPUtf8(code.readUnsignedShort());
            if (CodeAttribute.tag.equals(name)) throw new IOException("nested Code attribute");
            code.skipNBytes(Integer.toUnsignedLong(code.readInt()));
        }
        if (code.read() != -1) throw new IOException("unexpected trailing Code data");
    }

    // CodeIterator walks the stored instructions, including unreachable bytes. Check
    // operand constraints that its length decoder leaves to the caller.
    private static void validateInstructions(CodeAttribute code, int major) throws IOException, BadBytecode {
        var iterator = code.iterator();
        int length = code.getCodeLength();
        var starts = new BitSet(length);
        var targets = new BitSet(length);
        var pool = code.getConstPool();
        while (iterator.hasNext()) {
            int pc = iterator.next();
            int opcode = iterator.byteAt(pc);
            int next = iterator.lookAhead();
            if (opcode > JSR_W || next <= pc || next > length) throw new IOException("invalid instruction encoding");
            starts.set(pc);
            validateLocal(iterator, pc, opcode, code.getMaxLocals(), major);
            validateConstantOperand(iterator, pc, opcode, pool, major);
            if ((opcode >= IFEQ && opcode <= JSR) || opcode == IFNULL || opcode == IFNONNULL) {
                addTarget(targets, length, pc, iterator.s16bitAt(pc + 1));
            } else if (opcode == GOTO_W || opcode == JSR_W) {
                addTarget(targets, length, pc, iterator.s32bitAt(pc + 1));
            } else if (opcode == TABLESWITCH || opcode == LOOKUPSWITCH) {
                validateSwitch(iterator, pc, opcode, targets);
            }
        }
        targets.andNot(starts);
        if (!targets.isEmpty()) throw new IOException("branch target is not an instruction boundary");

        var handlers = code.getExceptionTable();
        for (int i = 0; i < handlers.size(); i++) {
            int start = handlers.startPc(i), end = handlers.endPc(i), handler = handlers.handlerPc(i);
            if (start >= end || !starts.get(start) || (end != length && !starts.get(end)) || !starts.get(handler)) {
                throw new IOException("invalid exception handler range");
            }
            if (handlers.catchType(i) != 0) requireTag(pool.getTag(handlers.catchType(i)), CONST_Class);
        }
    }

    private static void validateLocal(CodeIterator code, int pc, int opcode, int maxLocals, int major) throws IOException {
        int index;
        if (opcode == WIDE) {
            opcode = code.byteAt(pc + 1);
            if (!hasLocalOperand(opcode)) throw new IOException("invalid wide instruction");
            index = code.u16bitAt(pc + 2);
        } else if (hasLocalOperand(opcode)) {
            index = code.byteAt(pc + 1);
        } else if (opcode >= ILOAD_0 && opcode <= ALOAD_3) {
            index = (opcode - ILOAD_0) % 4;
            opcode = ILOAD + (opcode - ILOAD_0) / 4;
        } else if (opcode >= ISTORE_0 && opcode <= ASTORE_3) {
            index = (opcode - ISTORE_0) % 4;
            opcode = ISTORE + (opcode - ISTORE_0) / 4;
        } else {
            index = -1;
        }
        if (major >= 51 && (opcode == JSR || opcode == JSR_W || opcode == RET)) {
            throw new IOException("obsolete subroutine instruction");
        }
        int slots = switch (opcode) {
            case LLOAD, DLOAD, LSTORE, DSTORE -> 2;
            default -> 1;
        };
        if (index >= 0 && index + slots > maxLocals) throw new IOException("invalid local variable index");
    }

    private static boolean hasLocalOperand(int opcode) {
        return (opcode >= ILOAD && opcode <= ALOAD) || (opcode >= ISTORE && opcode <= ASTORE)
                || opcode == RET || opcode == IINC;
    }

    private static void validateConstantOperand(CodeIterator code, int pc, int opcode, ConstPool pool, int major)
            throws IOException {
        switch (opcode) {
            case LDC, LDC_W, LDC2_W -> {
                int index = opcode == LDC ? code.byteAt(pc + 1) : code.u16bitAt(pc + 1);
                int tag = pool.getTag(index);
                boolean twoSlots = opcode == LDC2_W;
                if (tag == CONST_Dynamic) {
                    String type = pool.getDynamicType(index);
                    if (twoSlots != (type.equals("J") || type.equals("D"))) {
                        throw new IOException("dynamic constant has the wrong slot width");
                    }
                } else if (twoSlots) {
                    requireTag(tag, CONST_Long, CONST_Double);
                } else {
                    requireTag(tag, CONST_Integer, CONST_Float, CONST_String, CONST_Class, CONST_MethodType, CONST_MethodHandle);
                }
            }
            case GETSTATIC, PUTSTATIC, GETFIELD, PUTFIELD -> requireTag(pool.getTag(code.u16bitAt(pc + 1)), CONST_Fieldref);
            case INVOKEVIRTUAL -> requireTag(pool.getTag(code.u16bitAt(pc + 1)), CONST_Methodref);
            case INVOKESPECIAL, INVOKESTATIC -> {
                int tag = pool.getTag(code.u16bitAt(pc + 1));
                if (major < 52 || tag != CONST_InterfaceMethodref) requireTag(tag, CONST_Methodref);
            }
            case INVOKEINTERFACE -> {
                int index = code.u16bitAt(pc + 1);
                requireTag(pool.getTag(index), CONST_InterfaceMethodref);
                if (code.byteAt(pc + 3) != 1 + Descriptor.paramSize(pool.getInterfaceMethodrefType(index))
                        || code.byteAt(pc + 4) != 0) throw new IOException("invalid invokeinterface operands");
            }
            case INVOKEDYNAMIC -> {
                requireTag(pool.getTag(code.u16bitAt(pc + 1)), CONST_InvokeDynamic);
                if (code.u16bitAt(pc + 3) != 0) throw new IOException("invalid invokedynamic operands");
            }
            case ANEWARRAY, CHECKCAST, INSTANCEOF -> requireTag(pool.getTag(code.u16bitAt(pc + 1)), CONST_Class);
            case NEW, MULTIANEWARRAY -> {
                int index = code.u16bitAt(pc + 1);
                requireTag(pool.getTag(index), CONST_Class);
                int rank = Descriptor.arrayDimension(pool.getClassInfo(index));
                if (opcode == NEW ? rank != 0 : code.byteAt(pc + 3) == 0 || code.byteAt(pc + 3) > rank) {
                    throw new IOException("invalid allocation type or dimensions");
                }
            }
            case NEWARRAY -> {
                int type = code.byteAt(pc + 1);
                if (type < T_BOOLEAN || type > T_LONG) throw new IOException("invalid primitive array type");
            }
            default -> { }
        }
    }

    private static void requireTag(int actual, int... allowed) throws IOException {
        for (int tag : allowed) {
            if (tag == actual) return;
        }
        throw new IOException("invalid constant pool operand");
    }

    private static void validateSwitch(CodeIterator code, int pc, int opcode, BitSet targets) throws IOException {
        int data = (pc + 4) & ~3;
        for (int i = pc + 1; i < data; i++) {
            if (code.byteAt(i) != 0) throw new IOException("invalid switch padding");
        }
        int length = code.getCodeLength();
        addTarget(targets, length, pc, code.s32bitAt(data));
        if (opcode == TABLESWITCH) {
            long count = (long) code.s32bitAt(data + 8) - code.s32bitAt(data + 4) + 1;
            if (count <= 0 || data + 12 + 4 * count != code.lookAhead()) throw new IOException("invalid tableswitch range");
            for (int entry = data + 12; entry < code.lookAhead(); entry += 4) {
                addTarget(targets, length, pc, code.s32bitAt(entry));
            }
        } else {
            int count = code.s32bitAt(data + 4);
            if (count < 0 || data + 8 + 8L * count != code.lookAhead()) throw new IOException("invalid lookupswitch size");
            long previousKey = (long) Integer.MIN_VALUE - 1;
            for (int entry = data + 8; entry < code.lookAhead(); entry += 8) {
                int key = code.s32bitAt(entry);
                if (key <= previousKey) throw new IOException("unordered lookupswitch keys");
                previousKey = key;
                addTarget(targets, length, pc, code.s32bitAt(entry + 4));
            }
        }
    }

    private static void addTarget(BitSet targets, int length, int pc, int offset) throws IOException {
        long target = (long) pc + offset;
        if (target < 0 || target >= length) throw new IOException("branch target outside bytecode");
        targets.set((int) target);
    }

    static final class UnsupportedInput extends Exception {
        private static final long serialVersionUID = 1L;

        UnsupportedInput(String message) { super(message); }
    }
}
