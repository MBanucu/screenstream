package io.github.mbanucu.screenstream.ui;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import io.github.mbanucu.control.Args;
import io.github.mbanucu.control.Reply;

/**
 * The Java half of {@code test/test_ui_gesture.py}.
 *
 * <p>It checks the instruction and selector grammar the capture app's
 * {@code Sequence.java} defines, then runs scripts against a fake driver: the
 * dispatch order, the centre of a node, a refused coordinate, a failed
 * instruction with its snapshot revision, a script the parser rejects before
 * anything runs, the one-sequence-at-a-time rule and the control replies. It
 * also writes real {@code actions.jsonl} lines through {@link UiMethods}, which
 * the Python test parses.
 *
 * <p>No Android type is touched: {@link UiService} is the only class that knows
 * {@code dispatchGesture}, and the device half is left to a phone run.
 *
 * <p>Usage: {@code java ... UiGestureProbe <output-directory>}.
 */
public final class UiGestureProbe {

    private static final List<String> SUMMARY = new ArrayList<>();
    private static int refusals;

    private UiGestureProbe() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1) {
            throw new IllegalArgumentException("usage: UiGestureProbe <output-directory>");
        }
        Path out = Paths.get(args[0]);
        Files.createDirectories(out);

        parser();
        selectors();
        runner();
        gate();
        control(out);
        busy();

        Files.write(out.resolve("summary.txt"),
                (String.join("\n", SUMMARY) + "\n").getBytes(StandardCharsets.UTF_8));
        System.out.println("ui gestures: grammar, selectors and " + refusals
                + " refusals checked");
        System.out.println("ui gestures: dispatch order, bounds, failure revision checked");
        System.out.println("ui gestures: serialisation, timeout, busy and replies checked");
    }

    // --- grammar ----------------------------------------------------------

    private static void parser() {
        UiSequence sequence = UiSequence.parse(
                "tap 10 20; swipe 1 2 3 4; swipe 1 2 3 4 300; tap-id save;"
                        + " tap-id save 2000; tap-text \"Save\" 2000; text \"Alice Smith\";"
                        + " back; home; wait text=Running 3000;"
                        + " wait-gone \"id=card text=hotel\"; wait-change;"
                        + " wait-change 2000; wait-quiet 250; wait-quiet 250 5000;"
                        + " expect text=Stopped; expect-gone text=Saving");
        eq(17, sequence.size());
        note("parser_steps", sequence.size());
        eq("Alice Smith", sequence.instructions().get(6).arg(0));
        note("parser_text", sequence.instructions().get(6).arg(0));
        eq("wait-gone \"id=card text=hotel\"",
                sequence.instructions().get(10).text());
        note("parser_quoted", sequence.instructions().get(10).text());
        eq(2, sequence.instructions().get(10).selector.size());
        eq("id=card text=hotel", sequence.instructions().get(10).selector.spec());

        refuses("", "no script");
        refuses("  ; ", "no instructions");
        refuses("tap 1 2; text \"unclosed", "an unclosed quote");
        refuses("dance", "no instruction called dance");
        refuses("tap 1", "tap takes 2 arguments, not 1");
        refuses("tap x 2", "tap wants a number, not x");
        refuses("swipe 1 2 3", "swipe takes 4 to 5 arguments, not 3");
        refuses("swipe 1 2 3 4 6000", "swipe wants ms of 1 to 5000, not 6000");
        refuses("tap-id", "tap-id takes 1 to 2 arguments, not 0");
        refuses("wait", "wait takes 1 to 2 arguments, not 0");
        refuses("wait foo", "foo is no matcher");
        refuses("wait colour=red", "no matcher called colour");
        refuses("wait text=x 0", "wait wants a timeout of 1 to 60000, not 0");
        refuses("expect", "expect takes 1 arguments, not 0");
        refuses("back now", "back takes 0 arguments, not 1");
        refuses("wait-change 0", "wait-change wants a timeout of 1 to 60000, not 0");
        refuses("wait-quiet", "wait-quiet takes 1 to 2 arguments, not 0");
        refusesAt("back; back; wait 1000", 3, 3, "wait 1000", "1000 is no matcher");
        note("parser_refusals", refusals);
    }

    private static void refuses(String script, String fragment) {
        try {
            UiSequence.parse(script);
        } catch (IllegalArgumentException refused) {
            check(refused.getMessage() != null && refused.getMessage().contains(fragment),
                    "wrong refusal for \"" + script + "\": " + refused.getMessage());
            refusals++;
            return;
        }
        throw new AssertionError("accepted a script the capture app refuses: " + script);
    }

    /** A refusal names the instruction without repeating its number in the why. */
    private static void refusesAt(String script, int step, int steps, String instruction,
            String why) {
        try {
            UiSequence.parse(script);
        } catch (UiSequence.Refusal refused) {
            eq(step, refused.step);
            eq(steps, refused.steps);
            eq(instruction, refused.instruction);
            eq(why, refused.getMessage());
            check(!refused.getMessage().startsWith(step + ": "),
                    "the why repeats the step number: " + refused.getMessage());
            refusals++;
            return;
        }
        throw new AssertionError("accepted a script the capture app refuses: " + script);
    }

    // --- selectors --------------------------------------------------------

    private static void selectors() {
        UiNode decoy = UiNode.builder()
                .id("com.example:id/card")
                .cls("android.widget.TextView")
                .text("motel")
                .bounds(0, 0, 100, 100)
                .build();
        UiNode card = UiNode.builder()
                .id("com.example:id/card")
                .cls("android.widget.TextView")
                .text("hotel")
                .desc("the hotel card")
                .bounds(100, 200, 300, 400)
                .build();
        UiNode input = UiNode.builder()
                .id("com.example:id/name")
                .cls("android.widget.EditText")
                .text("")
                .bounds(0, 400, 1000, 500)
                .editable(true)
                .build();
        UiNode root = UiNode.builder()
                .cls("android.widget.FrameLayout")
                .bounds(0, 0, 1080, 2400)
                .add(decoy)
                .add(card)
                .add(input)
                .build();

        UiSelector same = UiSelector.parse(2, "id=card text=hotel");
        check(same.find(root) == card, "id= and text= did not find the same node");
        note("selector_same_node", "yes");
        check(UiSelector.parse(1, "id=com.example:id/card text=hotel").find(root) == card,
                "the full resource id did not find the card");
        note("selector_full_id", "yes");
        check(UiSelector.parse(1, "id=nope").find(root) == null,
                "a missing id found a node");
        check(UiSelector.parse(1, "contains=hotel").find(root) == card,
                "contains= did not search the text");
        check(UiSelector.parse(1, "contains=the hotel card").find(root) == card,
                "contains= did not search the description");
        check(UiSelector.parse(1, "desc=the hotel card").find(root) == card,
                "desc= did not match");
        check(UiSelector.parse(1, "class=android.widget.EditText").find(root) == input,
                "class= did not match");
        check(UiSelector.parse(1, "xml=android.widget.EditText").find(root) == input,
                "xml= did not match the rendered node line");
        note("selector_operators", "text,contains,id,desc,class,xml");
        eq("id=card text=hotel", same.spec());
    }

    // --- the runner -------------------------------------------------------

    private static void runner() {
        FakeDriver driver = new FakeDriver(tree());
        List<UiAction> actions = new ArrayList<>();
        UiSequenceRunner runner = new UiSequenceRunner(driver, actions::add);

        UiOutcome ok = runner.run(UiSequence.parse(
                "tap 540 1200; text Alice; tap-id save;"
                        + " wait \"id=card text=hotel\" 3000; expect text=hotel"));
        eq(UiOutcome.OK, ok.code);
        eq(0, ok.step);
        eq(5, ok.steps);
        eq(41L, ok.revision);
        eq(5, actions.size());
        eq("tap", actions.get(0).kind);
        eq("tap 540 1200", actions.get(0).detail);
        eq("text Alice", actions.get(1).detail);
        eq("540,1200,50", driver.strokes.get(0));
        eq("Alice", driver.typed.get(0));
        note("typed_text", driver.typed.get(0));
        note("typed_count", driver.typed.size());
        eq("200,550,50", driver.strokes.get(1));
        note("ok_result", ok.code);
        note("ok_steps", ok.steps);
        note("ok_revision", ok.revision);
        note("ok_actions", actions.size());
        check(actions.get(0).end_ns >= actions.get(0).start_ns,
                "an action ended before it started");

        // --- a failed instruction names itself and the revision -------------
        FakeDriver failing = new FakeDriver(tree());
        List<UiAction> failedActions = new ArrayList<>();
        UiOutcome failed = new UiSequenceRunner(failing, failedActions::add)
                .run(UiSequence.parse("tap 10 20; expect text=Missing"));
        eq(UiOutcome.FAILED, failed.code);
        eq(2, failed.step);
        eq("expect text=Missing", failed.instruction);
        check(failed.why.contains("does not hold"), "the why is: " + failed.why);
        eq(41L, failed.revision);
        eq("expect text=Missing — failed", failedActions.get(1).detail);
        note("fail_result", failed.code);
        note("fail_step", failed.step);
        note("fail_instruction", failed.instruction);
        note("fail_why", failed.why);
        note("fail_revision", failed.revision);
        note("fail_detail", failedActions.get(1).detail);

        // --- a coordinate outside the screen is refused, not clamped ---------
        FakeDriver outside = new FakeDriver(tree());
        UiOutcome rejected = new UiSequenceRunner(outside, null)
                .run(UiSequence.parse("tap 2000 100"));
        eq(UiOutcome.FAILED, rejected.code);
        check(rejected.why.contains("outside the screen bounds 1080x2400"),
                "the refusal is: " + rejected.why);
        check(outside.strokes.isEmpty(), "an outside point was dispatched");
        eq(41L, rejected.revision);
        note("outside_result", rejected.code);
        note("outside_why", rejected.why);
        note("outside_strokes", outside.strokes.size());

        // --- a swipe checks both ends before it dispatches -------------------
        FakeDriver swipe = new FakeDriver(tree());
        UiOutcome badSwipe = new UiSequenceRunner(swipe, null)
                .run(UiSequence.parse("swipe 10 10 10 3000 200"));
        eq(UiOutcome.FAILED, badSwipe.code);
        check(badSwipe.why.contains("outside the screen bounds"),
                "the swipe refusal is: " + badSwipe.why);
        check(swipe.strokes.isEmpty(), "an outside swipe was dispatched");
        UiOutcome goodSwipe = new UiSequenceRunner(swipe, null)
                .run(UiSequence.parse("swipe 10 10 100 300 250; back; home"));
        eq(UiOutcome.OK, goodSwipe.code);
        eq(Collections.singletonList("10,10,100,300,250"), swipe.strokes);
        check(swipe.backs == 1, "back was not sent");
        check(swipe.homes == 1, "home was not sent");
        note("swipe_checked", "both ends");

        // --- a sliding menu has to hold still before tap-text --------------
        FakeDriver steady = new FakeDriver(tree());
        UiOutcome held = new UiSequenceRunner(steady, null)
                .run(UiSequence.parse("tap-text Save 3000"));
        eq(UiOutcome.OK, held.code);
        eq(2, steady.probes);
        note("steady_probes", steady.probes);

        // --- the waits ------------------------------------------------
        FakeDriver waiting = new FakeDriver(tree());
        UiOutcome waits = new UiSequenceRunner(waiting, null)
                .run(UiSequence.parse("wait-gone text=Gone; wait-change 1000;"
                        + " wait-quiet 250 5000"));
        eq(UiOutcome.OK, waits.code);
        note("waits", "gone,change,quiet");

        FakeDriver quietTimeout = new FakeDriver(tree());
        quietTimeout.still = 0;
        quietTimeout.stillGrows = false;
        UiOutcome quietFailed = new UiSequenceRunner(quietTimeout, null)
                .run(UiSequence.parse("wait-quiet 250 1000"));
        eq(UiOutcome.FAILED, quietFailed.code);
        check(quietFailed.why.contains("was not still"), quietFailed.why);
        note("quiet_timeout", quietFailed.why);
    }

    // --- the gate ---------------------------------------------------------

    private static void gate() {
        UiGestureGate gate = new UiGestureGate();
        AtomicInteger live = new AtomicInteger();
        AtomicInteger most = new AtomicInteger();
        List<String> results = Collections.synchronizedList(new ArrayList<>());
        List<Thread> threads = new ArrayList<>();
        for (int i = 0; i < 4; i++) {
            threads.add(new Thread(() -> {
                String result = gate.run(callback -> {
                    int now = live.incrementAndGet();
                    most.accumulateAndGet(now, Math::max);
                    Thread finishing = new Thread(() -> {
                        sleep(40);
                        live.decrementAndGet();
                        callback.finished(true);
                    }, "finish");
                    finishing.start();
                    return true;
                }, 2000);
                results.add(String.valueOf(result));
            }, "gesture-" + i));
        }
        for (Thread thread : threads) {
            thread.start();
        }
        for (Thread thread : threads) {
            join(thread);
        }
        eq(1, most.get());
        eq(4, results.size());
        for (String result : results) {
            eq("null", result);
        }
        note("gate_concurrent", most.get());

        // --- no word back: a timeout, never a retry --------------------------
        AtomicInteger dispatches = new AtomicInteger();
        long started = System.nanoTime();
        String timeout = gate.run(callback -> {
            dispatches.incrementAndGet();
            return true;
        }, 50);
        long elapsedMs = (System.nanoTime() - started) / 1_000_000L;
        check(timeout != null && timeout.contains("gesture timeout after 50 ms"),
                "the timeout sentence is: " + timeout);
        eq(1, dispatches.get());
        check(elapsedMs < 1000, "the bound took " + elapsedMs + " ms");
        note("gate_timeout_why", timeout);
        note("gate_dispatch_count", dispatches.get());

        String refused = gate.run(callback -> false, 50);
        check(refused != null && refused.contains("would not take"), refused);
        note("gate_refused", refused);
    }

    // --- the control methods ---------------------------------------------

    private static void control(Path out) throws Exception {
        File files = out.resolve("files").toFile();
        File cache = out.resolve("cache").toFile();
        Files.createDirectories(files.toPath());
        Files.createDirectories(cache.toPath());
        FakeDriver driver = new FakeDriver(tree());
        FakeSource source = new FakeSource(driver);
        UiMethods methods = new UiMethods(source, files, cache);

        Reply tap = call(methods, "ui_tap",
                Args.builder().put("x", 10).put("y", 20).build());
        eq(0, tap.code);
        check(tap.data.contains("result=0"), tap.data);
        check(tap.data.contains("instruction=\n") || tap.data.endsWith("instruction="),
                "a successful tap named an instruction: " + tap.data);
        check(tap.data.contains("revision=41"), tap.data);
        note("ui_tap_result", 0);
        note("ui_tap_revision", 41);

        Reply swipe = call(methods, "ui_swipe", Args.builder()
                .put("x1", 1).put("y1", 2).put("x2", 3).put("y2", 4).build());
        eq(0, swipe.code);
        eq("1,2,3,4,200", driver.strokes.get(driver.strokes.size() - 1));

        Reply refused = call(methods, "ui_tap",
                Args.builder().put("x", 2000).put("y", 100).build());
        eq(400, refused.code);
        check(refused.data.contains("result=1"), refused.data);
        check(refused.data.contains("outside the screen bounds"), refused.data);
        eq(2, driver.strokes.size());
        note("ui_tap_outside", refused.data.replace("\n", " | "));

        Reply bad = call(methods, "ui_tap", Args.builder().put("x", "left").build());
        eq(400, bad.code);
        check(bad.data.contains("whole-number"), bad.data);
        Reply noScript = call(methods, "ui_sequence", Args.EMPTY);
        eq(400, noScript.code);
        check(noScript.data.contains("needs a script"), noScript.data);
        Reply script = call(methods, "ui_sequence", Args.builder()
                .put("script", "tap 10 20; expect text=Missing").build());
        eq(400, script.code);
        check(script.data.contains("step=2"), script.data);
        check(script.data.contains("instruction=expect text=Missing"), script.data);
        check(script.data.contains("revision=41"), script.data);
        note("ui_sequence_fail", script.data.replace("\n", " | "));

        // --- a refused script names the instruction it could not parse -----
        int strokesBeforeRefusal = driver.strokes.size();
        int backsBeforeRefusal = driver.backs;
        Reply refusedScript = call(methods, "ui_sequence", Args.builder()
                .put("script", "tap 10 20; wait 1000; tap 30 40; back").build());
        eq(400, refusedScript.code);
        check(refusedScript.data.contains("result=2"), refusedScript.data);
        check(refusedScript.data.contains("state=failed"), refusedScript.data);
        check(refusedScript.data.contains("step=2\n"), refusedScript.data);
        check(refusedScript.data.contains("steps=4\n"), refusedScript.data);
        check(refusedScript.data.contains("instruction=wait 1000\n"), refusedScript.data);
        check(refusedScript.data.contains("why=1000 is no matcher\n"), refusedScript.data);
        check(refusedScript.data.contains("revision=0"), refusedScript.data);
        check(driver.strokes.size() == strokesBeforeRefusal,
                "a refused script dispatched a tap");
        check(driver.backs == backsBeforeRefusal, "a refused script dispatched back");
        note("parse_fail_reply", refusedScript.data.replace("\n", " | "));
        note("parse_fail_dispatched", driver.strokes.size() - strokesBeforeRefusal
                + driver.backs - backsBeforeRefusal);

        source.available = false;
        Reply off = call(methods, "ui_tap",
                Args.builder().put("x", 1).put("y", 2).build());
        eq(400, off.code);
        check(off.data.contains("result=2") && off.data.contains("accessibility off"),
                off.data);
        note("ui_off_why", off.data.replace("\n", " | "));
        source.available = true;

        Reply unknown = methods.handle("ui_dance", Args.EMPTY);
        check(unknown == null, "an unknown method was answered");
        note("actions_dir", new File(files, "ui").getAbsolutePath());
    }

    /** A second script while one is blocked in a tap is refused, not interleaved. */
    private static void busy() throws Exception {
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        FakeDriver driver = new FakeDriver(tree());
        driver.tapGate = entered;
        driver.tapRelease = release;
        FakeSource source = new FakeSource(driver);
        File files = new File(System.getProperty("java.io.tmpdir"),
                "screenstream-ui-gesture-busy-" + System.nanoTime());
        UiMethods methods = new UiMethods(source, files);

        final Reply[] first = new Reply[1];
        Thread running = new Thread(() -> first[0] = call(methods, "ui_sequence",
                Args.builder().put("script", "tap 10 20").build()), "sequence");
        running.start();
        check(entered.await(5, TimeUnit.SECONDS), "the first sequence never tapped");
        Reply second = call(methods, "ui_sequence",
                Args.builder().put("script", "tap 30 40").build());
        eq(400, second.code);
        check(second.data.contains("result=2")
                        && second.data.contains("a sequence is already running"),
                second.data);
        note("busy_result", second.data.replace("\n", " | "));
        release.countDown();
        join(running);
        check(first[0] != null && first[0].code == 0,
                "the first sequence did not finish: " + (first[0] == null ? "null" : first[0].data));
        note("busy_first", first[0].data.replace("\n", " | "));
    }

    // --- fixtures ---------------------------------------------------------

    private static UiNode tree() {
        UiNode card = UiNode.builder()
                .id("com.example:id/card")
                .cls("android.widget.TextView")
                .text("hotel")
                .desc("the hotel card")
                .bounds(100, 200, 300, 400)
                .build();
        UiNode save = UiNode.builder()
                .id("com.example:id/save")
                .cls("android.widget.Button")
                .text("Save")
                .bounds(100, 500, 300, 600)
                .clickable(true)
                .build();
        UiNode missing = UiNode.builder()
                .id("com.example:id/other")
                .cls("android.widget.TextView")
                .text("other")
                .bounds(0, 600, 100, 700)
                .build();
        return UiNode.builder()
                .cls("android.widget.FrameLayout")
                .bounds(0, 0, 1080, 2400)
                .add(card)
                .add(save)
                .add(missing)
                .build();
    }

    private static Reply call(UiMethods methods, String method, Args args) {
        Reply reply = methods.handle(method, args);
        check(reply != null, method + " was not handled");
        return reply;
    }

    private static void note(String key, Object value) {
        SUMMARY.add(key + "=" + String.valueOf(value).replace('\n', '|'));
    }

    private static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }

    private static void eq(Object expected, Object actual) {
        if (expected == null ? actual != null : !expected.equals(actual)) {
            throw new AssertionError("expected " + expected + ", got " + actual);
        }
    }

    private static void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }

    private static void join(Thread thread) {
        try {
            thread.join(5000);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }

    /** A driver with a fixed tree, a fake clock and a record of what it dispatched. */
    private static final class FakeDriver implements UiSequenceRunner.Driver {
        final UiSnapshot snapshot;
        final List<String> strokes = Collections.synchronizedList(new ArrayList<>());
        final List<String> typed = Collections.synchronizedList(new ArrayList<>());
        int backs;
        int homes;
        int probes;
        long ns = 1_000_000_000L;
        long ms = 10_000L;
        long events = 1;
        long still = 5000;
        boolean stillGrows = true;
        long lastEventMs = 10_000L;
        CountDownLatch tapGate;
        CountDownLatch tapRelease;

        FakeDriver(UiNode root) {
            snapshot = new UiSnapshot(97123456789012L, 97123456L, 41,
                    new int[] {1080, 2400}, 0, "com.example", "app", root);
        }

        @Override
        public UiSnapshot probe() {
            probes++;
            return snapshot;
        }

        @Override
        public UiSnapshot read() {
            return snapshot;
        }

        @Override
        public UiSnapshot current() {
            return snapshot;
        }

        @Override
        public long nowNs() {
            ns += 1_000_000L;
            return ns;
        }

        @Override
        public long nowMs() {
            return ms;
        }

        @Override
        public String tap(int x, int y) {
            strokes.add(x + "," + y + ",50");
            if (tapGate != null) {
                tapGate.countDown();
            }
            if (tapRelease != null) {
                try {
                    tapRelease.await(5, TimeUnit.SECONDS);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                }
            }
            return null;
        }

        @Override
        public String swipe(int x1, int y1, int x2, int y2, int ms) {
            strokes.add(x1 + "," + y1 + "," + x2 + "," + y2 + "," + ms);
            return null;
        }

        @Override
        public String typeText(String value) {
            typed.add(value);
            return null;
        }

        @Override
        public String back() {
            backs++;
            return null;
        }

        @Override
        public String home() {
            homes++;
            return null;
        }

        @Override
        public void await(long ms) {
            this.ms += Math.max(1, ms);
            events++;
            if (stillGrows) {
                still += ms;
            }
        }

        @Override
        public long events() {
            return events;
        }

        @Override
        public long stillMs() {
            return still;
        }
    }

    private static final class FakeSource implements UiMethods.Source {
        final UiSnapshot snapshot;
        final UiSequenceRunner.Driver driver;
        final UiEventRing ring = new UiEventRing();
        boolean available = true;

        FakeSource(UiSequenceRunner.Driver driver) {
            this.driver = driver;
            this.snapshot = driver.current();
        }

        @Override
        public boolean available() {
            return available;
        }

        @Override
        public UiSnapshot snapshot(String scope) {
            return snapshot;
        }

        @Override
        public UiSnapshot current() {
            return snapshot;
        }

        @Override
        public int eventCount() {
            return ring.size();
        }

        @Override
        public List<UiEvent> events(int limit, boolean since, long revision) {
            return ring.recent(limit, since, revision);
        }

        @Override
        public UiEventRing ring() {
            return ring;
        }

        @Override
        public UiSequenceRunner.Driver gestures() {
            return driver;
        }
    }
}
