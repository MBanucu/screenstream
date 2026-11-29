package io.github.mbanucu.screenstream.ui;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * A selector: several matchers that have to hold on the <em>same</em> node.
 *
 * <p>The grammar is the capture app's, so a harness step needs no rewrite:
 * {@code text=Save}, {@code contains=saved}, {@code id=save},
 * {@code desc=Close}, {@code class=android.widget.EditText} and
 * {@code xml=class="android.widget.EditText"}. Terms are separated by
 * whitespace and a value with a space is quoted in the instruction:
 *
 * <pre>
 * tap-id save
 * wait "id=card_name text=hotel" 3000
 * </pre>
 *
 * <p>An {@code id} is the last part of a resource id, as the harness writes it
 * ({@code id=save} matches {@code org.example:id/save}); the full id is accepted
 * too. {@code text} is exactly that text, {@code contains} is a substring of the
 * text or the content description, and {@code xml} is a fragment of the node's
 * line as {@link XmlEncoder} would write it (there is no raw dump to search on
 * the read side, so the line is rendered from the model).
 *
 * <p>This class has no Android dependency: a selector is plain data and a match
 * is a walk of the {@link UiNode} tree, which is what makes the grammar testable
 * on the build machine.
 */
public final class UiSelector {

    private final List<Term> terms;

    private UiSelector(List<Term> terms) {
        this.terms = Collections.unmodifiableList(terms);
    }

    /**
     * Parses one selector, the whole argument of an instruction.
     *
     * <p>A term starts with {@code key=}. A word without an {@code =} continues
     * the previous term's value, which is how a quoted value that holds a space
     * survives the instruction tokenizer: {@code contains="saved configuration"}
     * arrives as one argument and is read back as one term, while
     * {@code id=card text=hotel} is still two.
     *
     * @param step the instruction's 1-based number, for the error sentence
     * @throws IllegalArgumentException with the step-prefixed message the
     *         capture app would have given
     */
    public static UiSelector parse(int step, String spec) {
        if (spec == null || spec.trim().isEmpty()) {
            throw new IllegalArgumentException(step + ": a selector needs at least one matcher");
        }
        List<String> terms = new ArrayList<>();
        for (String part : spec.trim().split("\\s+")) {
            if (part.indexOf('=') <= 0 && !terms.isEmpty()) {
                int last = terms.size() - 1;
                terms.set(last, terms.get(last) + " " + part);
            } else {
                terms.add(part);
            }
        }
        List<Term> parsed = new ArrayList<>(terms.size());
        for (String term : terms) {
            parsed.add(term(step, term));
        }
        return new UiSelector(parsed);
    }

    /**
     * A one-term selector, for the shortcuts that name a value directly.
     *
     * <p>{@code tap-id ID} and {@code tap-text TEXT} take the value unquoted
     * from the model, so a text holding a quote or an {@code =} is a value here
     * and not a fragment of a selector string.
     */
    static UiSelector of(String key, String value) {
        List<Term> terms = new ArrayList<>(1);
        terms.add(new Term(key, value == null ? "" : value));
        return new UiSelector(terms);
    }

    /** One term, with the same message the capture app uses for a bad matcher. */
    private static Term term(int step, String spec) {
        int at = spec.indexOf('=');
        if (at <= 0) {
            throw new IllegalArgumentException(step + ": " + spec + " is no matcher");
        }
        String key = spec.substring(0, at);
        String value = spec.substring(at + 1);
        switch (key) {
            case "text":
            case "contains":
            case "id":
            case "desc":
            case "class":
            case "xml":
                return new Term(key, value);
            default:
                throw new IllegalArgumentException(step + ": no matcher called " + key
                        + "; use text, contains, id, desc, class or xml");
        }
    }

    /**
     * The first node in document order that carries every term, or null.
     *
     * <p>The root is index 0 and a child's index is its position among its
     * siblings, as in the XML rendering; the {@code xml=} matcher sees that
     * index.
     */
    public UiNode find(UiNode root) {
        if (root == null) {
            return null;
        }
        return find(root, 0);
    }

    private UiNode find(UiNode node, int index) {
        if (matches(node, index)) {
            return node;
        }
        for (int i = 0; i < node.children.size(); i++) {
            UiNode found = find(node.children.get(i), i);
            if (found != null) {
                return found;
            }
        }
        return null;
    }

    /** Whether every term holds on this node; the index is only for {@code xml=}. */
    public boolean matches(UiNode node) {
        return matches(node, 0);
    }

    private boolean matches(UiNode node, int index) {
        if (node == null) {
            return false;
        }
        for (Term term : terms) {
            if (!term.matches(node, index)) {
                return false;
            }
        }
        return true;
    }

    /** The selector as it was written, with the terms in one space-separated line. */
    public String spec() {
        StringBuilder out = new StringBuilder();
        for (Term term : terms) {
            if (out.length() > 0) {
                out.append(' ');
            }
            out.append(term.key).append('=').append(term.value);
        }
        return out.toString();
    }

    /** The number of matchers; a selector with none cannot be built. */
    public int size() {
        return terms.size();
    }

    @Override
    public String toString() {
        return spec();
    }

    private static final class Term {
        final String key;
        final String value;

        Term(String key, String value) {
            this.key = key;
            this.value = value;
        }

        boolean matches(UiNode node, int index) {
            switch (key) {
                case "text":
                    return node.text.equals(value);
                case "contains":
                    return node.text.contains(value) || node.desc.contains(value);
                case "id":
                    // The harness writes the last part of a resource id; the full
                    // id is accepted as well, so both spellings find one node.
                    return node.id.equals(value) || node.id.endsWith("/" + value);
                case "desc":
                    return node.desc.equals(value);
                case "class":
                    return node.cls.equals(value);
                case "xml":
                    return XmlEncoder.nodeLine(node, index).contains(value);
                default:
                    return false;
            }
        }
    }
}
