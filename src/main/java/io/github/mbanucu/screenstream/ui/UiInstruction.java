package io.github.mbanucu.screenstream.ui;

import java.util.ArrayList;
import java.util.List;

/**
 * One instruction of a sequence, parsed so a typo is reported before the phone
 * starts doing things.
 *
 * <p>The grammar is the capture app's {@code Sequence}: a verb and its
 * arguments, with a value that contains a space quoted. {@link #text()} renders
 * the instruction as it was written (quoting the value back), which is what the
 * reply and {@code actions.jsonl} carry.
 *
 * <p>The bounds are the read-side safety rules: a swipe is at most
 * {@value #MAX_SWIPE_MS} ms and a timeout at most {@value #MAX_TIMEOUT_MS} ms,
 * so one control call cannot hold the sequence thread for an unbounded time. No
 * coordinate is checked here: that needs the snapshot's screen and happens when
 * the instruction runs.
 */
public final class UiInstruction {

    /** The longest a single swipe may be dispatched for. */
    public static final int MAX_SWIPE_MS = 5000;
    /** The longest any wait, tap lookup or timeout may be. */
    public static final int MAX_TIMEOUT_MS = 60000;
    /** What a tap looks for its node before giving up, as the capture app. */
    public static final int DEFAULT_TAP_MS = 5000;
    /** Long enough for a dialog to draw, short enough not to hide a hang. */
    public static final int DEFAULT_WAIT_MS = 3000;

    /** The 1-based position of the instruction in the script. */
    public final int number;
    public final String verb;
    /** The parsed selector, or null for a verb that takes none. */
    public final UiSelector selector;

    private final String[] args;

    private UiInstruction(int number, String verb, String[] args, UiSelector selector) {
        this.number = number;
        this.verb = verb;
        this.args = args;
        this.selector = selector;
    }

    /** Parses one instruction from one semicolon-separated piece of a script. */
    static UiInstruction parse(int number, String line) {
        List<String> words = new ArrayList<>();
        StringBuilder word = new StringBuilder();
        boolean quoted = false;
        for (int i = 0; i < line.length(); i++) {
            char c = line.charAt(i);
            if (c == '"') {
                quoted = !quoted;
            } else if (!quoted && Character.isWhitespace(c)) {
                if (word.length() > 0) {
                    words.add(word.toString());
                    word.setLength(0);
                }
            } else {
                word.append(c);
            }
        }
        if (quoted) {
            throw new IllegalArgumentException(number + ": an unclosed quote");
        }
        if (word.length() > 0) {
            words.add(word.toString());
        }
        if (words.isEmpty()) {
            throw new IllegalArgumentException(number + ": nothing to do");
        }
        String verb = words.remove(0);
        String[] args = words.toArray(new String[0]);
        return checked(number, verb, args);
    }

    /** The arity each instruction needs, and the matcher it takes. */
    private static UiInstruction checked(int number, String verb, String[] args) {
        UiSelector selector = null;
        switch (verb) {
            case "tap":
                arity(number, verb, args, 2, 2);
                number(number, verb, args[0]);
                number(number, verb, args[1]);
                break;
            case "swipe":
                arity(number, verb, args, 4, 5);
                for (String arg : args) {
                    number(number, verb, arg);
                }
                if (args.length > 4) {
                    between(number, verb, args[4], 1, MAX_SWIPE_MS, "ms");
                }
                break;
            case "tap-id":
            case "tap-text":
                arity(number, verb, args, 1, 2);
                if (args.length > 1) {
                    number(number, verb, args[1]);
                    between(number, verb, args[1], 1, MAX_TIMEOUT_MS, "a timeout");
                }
                break;
            case "wait":
            case "wait-gone":
                arity(number, verb, args, 1, 2);
                selector = UiSelector.parse(number, args[0]);
                if (args.length > 1) {
                    number(number, verb, args[1]);
                    between(number, verb, args[1], 1, MAX_TIMEOUT_MS, "a timeout");
                }
                break;
            case "expect":
            case "expect-gone":
                arity(number, verb, args, 1, 1);
                selector = UiSelector.parse(number, args[0]);
                break;
            case "wait-change":
                arity(number, verb, args, 0, 1);
                for (String arg : args) {
                    number(number, verb, arg);
                    between(number, verb, arg, 1, MAX_TIMEOUT_MS, "a timeout");
                }
                break;
            case "wait-quiet":
                arity(number, verb, args, 1, 2);
                for (String arg : args) {
                    number(number, verb, arg);
                    between(number, verb, arg, 1, MAX_TIMEOUT_MS, "a duration");
                }
                break;
            case "text":
                arity(number, verb, args, 1, 1);
                break;
            case "back":
            case "home":
                arity(number, verb, args, 0, 0);
                break;
            default:
                throw new IllegalArgumentException(number + ": no instruction called " + verb);
        }
        return new UiInstruction(number, verb, args, selector);
    }

    private static void arity(int number, String verb, String[] args, int least, int most) {
        if (args.length < least || args.length > most) {
            throw new IllegalArgumentException(number + ": " + verb + " takes "
                    + (least == most ? Integer.toString(least) : least + " to " + most)
                    + " arguments, not " + args.length);
        }
    }

    private static void number(int number, String verb, String arg) {
        try {
            Integer.parseInt(arg);
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(number + ": " + verb + " wants a number, not "
                    + arg);
        }
    }

    private static void between(int number, String verb, String arg, int least, int most,
            String what) {
        int value = Integer.parseInt(arg);
        if (value < least || value > most) {
            throw new IllegalArgumentException(number + ": " + verb + " wants " + what
                    + " of " + least + " to " + most + ", not " + value);
        }
    }

    /** The argument at that position; the parser has already checked it is there. */
    public String arg(int index) {
        return args[index];
    }

    /** The number of arguments. */
    public int arguments() {
        return args.length;
    }

    /** An argument as an int; the parser has already checked it is one. */
    public int intArg(int index) {
        return Integer.parseInt(args[index]);
    }

    /**
     * The timeout argument, or the instruction's default when it was omitted.
     *
     * @param index the argument position, or a number past the end
     */
    public int timeout(int index, int fallback) {
        return index < args.length ? Integer.parseInt(args[index]) : fallback;
    }

    /** The instruction as it was written, quoting a value that has a space. */
    public String text() {
        StringBuilder line = new StringBuilder(verb);
        for (String arg : args) {
            line.append(' ');
            if (arg.indexOf(' ') >= 0) {
                line.append('"').append(arg).append('"');
            } else {
                line.append(arg);
            }
        }
        return line.toString();
    }

    @Override
    public String toString() {
        return text();
    }
}
