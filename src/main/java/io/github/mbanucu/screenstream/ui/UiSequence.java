package io.github.mbanucu.screenstream.ui;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * A short script of instructions, run in one control call.
 *
 * <p>A harness that sends every tap, wait and capture as its own call pays a
 * round trip each time; this takes the whole straight line at once. The script
 * is one string, instructions separated by {@code ;}:
 *
 * <pre>
 * tap 540 1200; text "Alice Smith"; tap-id save;
 * wait "id=card_name text=hotel" 3000; wait-quiet 250
 * </pre>
 *
 * <p>The grammar and its defaults are the capture app's, so a harness port is
 * mechanical. The arity and number checks run before the phone does anything; a
 * failure at that point is a script refusal, not a half-run sequence.
 */
public final class UiSequence {

    /**
     * A script the parser refused, with the place and the instruction a reply
     * needs.
     *
     * <p>The sentence is the parser's without its {@code "k: "} prefix:
     * {@link #step} already names the instruction, so a reply does not repeat
     * the number in {@code why}. {@link #steps} is how many instructions the
     * script holds, not how many ran, because a refusal dispatches nothing.
     */
    public static final class Refusal extends IllegalArgumentException {

        /** The 1-based instruction the parser rejected. */
        public final int step;
        /** How many instructions the whole script holds. */
        public final int steps;
        /** The rejected instruction, trimmed, as it was written. */
        public final String instruction;

        private Refusal(int step, int steps, String instruction, String why) {
            super(why);
            this.step = step;
            this.steps = steps;
            this.instruction = instruction;
        }
    }

    private final List<UiInstruction> instructions;

    private UiSequence(List<UiInstruction> instructions) {
        this.instructions = Collections.unmodifiableList(instructions);
    }

    /**
     * Parses a whole script.
     *
     * @throws Refusal with the first rejected instruction's number, the
     *         script's instruction count, the text and the sentence
     * @throws IllegalArgumentException when the script holds no instruction
     */
    public static UiSequence parse(String script) {
        if (script == null || script.trim().isEmpty()) {
            throw new IllegalArgumentException("no script");
        }
        String[] pieces = script.split(";");
        int steps = 0;
        for (String piece : pieces) {
            if (!piece.trim().isEmpty()) {
                steps++;
            }
        }
        if (steps == 0) {
            throw new IllegalArgumentException("no instructions");
        }
        List<UiInstruction> parsed = new ArrayList<>();
        int number = 0;
        for (String piece : pieces) {
            String trimmed = piece.trim();
            if (trimmed.isEmpty()) {
                continue;
            }
            number++;
            try {
                parsed.add(UiInstruction.parse(number, trimmed));
            } catch (IllegalArgumentException refused) {
                throw new Refusal(number, steps, trimmed,
                        withoutNumber(number, refused.getMessage()));
            }
        }
        return new UiSequence(parsed);
    }

    /** Drops the parser's "k: " prefix, which {@link Refusal#step} carries. */
    private static String withoutNumber(int number, String message) {
        String prefix = number + ": ";
        return message != null && message.startsWith(prefix)
                ? message.substring(prefix.length()) : message;
    }

    /** The parsed instructions, in the order they run. */
    public List<UiInstruction> instructions() {
        return instructions;
    }

    /** How many instructions the script holds. */
    public int size() {
        return instructions.size();
    }
}
