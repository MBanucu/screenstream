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

    private final List<UiInstruction> instructions;

    private UiSequence(List<UiInstruction> instructions) {
        this.instructions = Collections.unmodifiableList(instructions);
    }

    /**
     * Parses a whole script.
     *
     * @throws IllegalArgumentException with the first instruction's number and
     *         sentence, exactly as the capture app reports a typo
     */
    public static UiSequence parse(String script) {
        if (script == null || script.trim().isEmpty()) {
            throw new IllegalArgumentException("no script");
        }
        List<UiInstruction> steps = new ArrayList<>();
        int number = 0;
        for (String piece : script.split(";")) {
            String trimmed = piece.trim();
            if (trimmed.isEmpty()) {
                continue;
            }
            number++;
            steps.add(UiInstruction.parse(number, trimmed));
        }
        if (steps.isEmpty()) {
            throw new IllegalArgumentException("no instructions");
        }
        return new UiSequence(steps);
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
