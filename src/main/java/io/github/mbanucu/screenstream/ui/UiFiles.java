package io.github.mbanucu.screenstream.ui;

import java.io.File;
import java.io.FileOutputStream;
import java.io.FilterOutputStream;
import java.io.IOException;
import java.io.OutputStream;

/**
 * Writes one file by staging it beside the target and renaming it into place.
 *
 * <p>The rename is the visibility point: a reader of the target sees either the
 * old file (or no file) or the complete new one, never a half-written dump. The
 * temporary lives in the target's own directory so the rename is on one
 * filesystem; a temporary on another mount would be a copy, not a rename.
 *
 * <p>No Android type appears here, so the invariant is tested on the build
 * machine with a body that pauses between its halves.
 */
public final class UiFiles {

    private UiFiles() {
    }

    /** Writes the bytes of one target; the body writes to the staged stream. */
    public interface Body {
        void write(OutputStream out) throws IOException;
    }

    /**
     * Stages {@code body} in a temporary beside {@code target} and renames it.
     *
     * @return the size of the file now at {@code target}
     */
    public static long write(File target, Body body) throws IOException {
        if (target == null) {
            throw new IllegalArgumentException("no target file");
        }
        if (body == null) {
            throw new IllegalArgumentException("no writer");
        }
        File parent = target.getAbsoluteFile().getParentFile();
        if (parent == null) {
            throw new IOException("target has no directory: " + target);
        }
        if (!parent.isDirectory() && !parent.mkdirs() && !parent.isDirectory()) {
            throw new IOException("could not create directory " + parent);
        }
        if (target.isDirectory()) {
            throw new IOException("target is a directory: " + target);
        }

        File temp = File.createTempFile("." + target.getName() + ".", ".tmp", parent);
        boolean renamed = false;
        try {
            Counting out = new Counting(new FileOutputStream(temp));
            try {
                body.write(out);
                out.flush();
                out.sync();
            } finally {
                out.close();
            }
            // rename(2) replaces an existing target atomically on the platforms
            // this runs on. If a filesystem refuses it, delete and retry: a tiny
            // gap is better than leaving the old file forever.
            renamed = temp.renameTo(target);
            if (!renamed) {
                if (target.exists() && !target.delete()) {
                    throw new IOException("could not replace " + target);
                }
                renamed = temp.renameTo(target);
            }
            if (!renamed) {
                throw new IOException("could not rename " + temp + " to " + target);
            }
            return target.length();
        } finally {
            if (!renamed && temp.exists()) {
                // A failed write leaves no partial file where a caller looks.
                temp.delete();
            }
        }
    }

    private static final class Counting extends FilterOutputStream {
        private long count;

        Counting(OutputStream out) {
            super(out);
        }

        @Override
        public void write(int b) throws IOException {
            out.write(b);
            count++;
        }

        @Override
        public void write(byte[] bytes, int offset, int length) throws IOException {
            out.write(bytes, offset, length);
            count += length;
        }

        void sync() throws IOException {
            if (out instanceof FileOutputStream) {
                ((FileOutputStream) out).getFD().sync();
            }
        }
    }
}
