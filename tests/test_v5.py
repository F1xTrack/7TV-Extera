"""v5 round trips at the Android/Telegram boundary. No network or real account."""
import ast
import copy
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import test_plugin as doubles


class Marker:
    def __init__(self, kind, value):
        self.kind, self.value = kind, value

    def getKey(self):
        return self.kind

    def getValue(self):
        return self.value


class Emoji(doubles.ReplacementSpan):
    def __init__(self, doc, metrics=None):
        self.documentId = doc

    def getDocumentId(self):
        return self.documentId


class TL_messageEntityCustomEmoji:
    def __init__(self, offset=0, doc=1):
        self.offset, self.length, self.document_id = offset, 2, doc


class TL_messageEntityCode:
    offset = 0
    length = 4


class Field:
    def __init__(self, value, selection=None):
        self.text = doubles.RichText(value)
        self.selection = selection or (self.text.length(),) * 2

    def addTextChangedListener(self, listener):
        self.listener = listener

    def getText(self):
        return self.text

    def getSelectionStart(self):
        return self.selection[0]

    def getSelectionEnd(self):
        return self.selection[1]

    def setSelection(self, first, last=None):
        self.selection = first, first if last is None else last

    def isFocused(self):
        return True

    def isShown(self):
        return True


def watcher(editor):
    return NS(account=0, revision=0, editor_ref=doubles.WeakRef(editor), spans=[], choices={},
              peers=[], busy=False, pending_literal=None, dialog=42)


class EditorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = env = doubles.load_plugin()
        src = (Path(__file__).parents[1] / "seven_tv_emojis.plugin").read_text(encoding="utf-8")
        compile(src, "seven_tv_emojis.plugin", "exec")
        tree = ast.parse(src)
        tree.body = [node for node in tree.body if isinstance(node, ast.ClassDef)
                     and node.name in ("_SevenBook", "_CaptionHook", "_CaptionCommitHook", "_EditFieldHook")]
        exec(compile(tree, "seven_tv_emojis.plugin", "exec"), env)
        self.users = [111, 222]
        self.logs = []
        env.update(
            time=time, jclass=lambda name: Emoji if name.endswith("AnimatedEmojiSpan") else type("Style", (), {}),
            System=NS(identityHashCode=id), WeakReference=doubles.WeakRef,
            UserConfig=NS(selectedAccount=0, getInstance=lambda i: NS(
                getClientUserId=lambda: self.users[i], isPremium=lambda: True)),
            Annotation=Marker, ReplacementSpan=doubles.ReplacementSpan,
            AnimatedEmojiSpan=Emoji, Spanned=NS(SPAN_EXCLUSIVE_EXCLUSIVE=33),
            SpannableStringBuilder=doubles.RichText, SpannableString=doubles.RichText,
            TLRPC=NS(TL_messageEntityCustomEmoji=TL_messageEntityCustomEmoji),
            ArrayList=doubles.JList, jarray=lambda _: list, Object=object, Boolean=bool,
            run_on_queue=lambda fn: fn(), run_on_ui_thread=lambda fn, delay=0: fn(),
            NotificationCenter=NS(messageReceivedByServer=1, replaceMessagesObjects=2,
                                  messagesDeleted=3, appDidLogout=4),
            BulletinHelper=NS(show_error=self.logs.append, show_info=self.logs.append,
                              show_success=self.logs.append),
            get_private_field=lambda obj, field: getattr(obj, field, None),
        )
        self.p = p = env["SevenTvEmojisPlugin"]()
        p._enabled = p._alive = p._registry_enabled = p._restore_edits = p._remember_variants = True
        p._generation = 1
        p._storage = Path(self.tmp.name)
        p.log = self.logs.append
        p._copy_java_fields = copy.copy
        p._hide_composer_suggestions = lambda w: None
        p._decorate = lambda *a: None
        p._input_account = lambda view: 0
        for key in ("books", "markers", "visuals", "wire_choices", "editors", "pending", "doc_cache",
                    "caption_jobs", "outgoing", "send_progress", "send_progress_tokens", "source_dimensions"):
            setattr(p, "_" + key, {})
        self.a = env["_Emote"]("a", "Wide", "A", "", "")
        self.b = env["_Emote"]("b", "Wide", "B", "", "")
        p._emotes = {"a": self.a, "b": self.b}
        p._emotes_by_code = {"Wide": [self.a, self.b]}
        p._account_cache(0).update(
            emotes={"A": [{"id": 31, "alt": "🙂"}, {"id": 32, "alt": "🙂"}],
                    "B": [{"id": 93, "alt": "🙂"}]},
            tile_layout={"A": env["_TILE_LAYOUT"], "B": env["_TILE_LAYOUT"]})

    def test_utf16_selection(self):
        select = self.env["_seven_selection"]
        self.assertEqual(select("a😀b", 2, 2), (3, 3))
        self.assertEqual(select("a😀b", 3, 2), (1, 3))
        self.assertEqual(select("a😀b", -1, -1), (4, 4))
        self.assertEqual(select("a😀b", 15, 0), (0, 4))

    def test_insertion_and_repeated_choice(self):
        editor = Field("😀 old, конец", (6, 3))
        w = watcher(editor)
        self.p._insert_composer_emote(w, editor, 6, 3, self.b)
        self.assertEqual(str(editor.text), "😀 Wide, конец")
        self.assertEqual(editor.selection, (7, 7))
        self.assertIs(w.choices[(3, 7)], self.b)
        self.p._insert_composer_emote(w, editor, 7, 7, self.a)
        self.assertEqual(str(editor.text), "😀 Wide Wide, конец")
        self.assertIs(w.choices[(3, 7)], self.b)
        self.assertIs(w.choices[(8, 12)], self.a)

    def test_rejected_insert_does_not_change_default(self):
        field = Field("old")
        replace = field.text.replace
        field.text.replace = lambda a, b, text: replace(a, b, str(text)[:3])
        self.p._insert_composer_emote(watcher(field), field, 0, 3, self.b)
        self.assertEqual(str(field.text), "old")
        self.assertFalse(self.p._preferences(0))
        self.assertTrue(self.logs)

    def test_persistence_reload_fallback_and_isolation(self):
        self.p._book(0).touch(self.b, True)
        self.p._books.clear()
        choose = lambda account: next(self.p._matches("Wide", account=account))[2]
        self.assertIs(choose(0), self.b)
        self.assertIs(choose(1), self.a)
        self.p._emotes_by_code["Wide"] = [self.a]
        self.assertIs(choose(0), self.a)
        self.p._emotes_by_code["Wide"].append(self.b)
        self.users[0] = 333
        self.assertIs(choose(0), self.a)
        self.users[0] = 111
        self.assertIs(choose(0), self.b)
        self.p._remember_variants = False
        self.assertIs(choose(0), self.a)

    def test_favorites_recents_and_search(self):
        book = self.p._book(0)
        for e in (self.a, self.b, self.a):
            book.touch(e, True)
        book.toggle_favorite(self.b)
        self.p._books.clear()
        state = dict(account=0, query="wi", channel_filter="$favorites")
        self.assertEqual(self.p._picker_results(state), [self.b])
        state["channel_filter"] = "$history"
        self.assertEqual(self.p._picker_results(state), [self.a, self.b])
        self.assertFalse(self.p._book(0).toggle_favorite(self.b))

    def test_explicit_and_literal_precede_defaults(self):
        self.p._book(0).touch(self.b, True)
        hits = list(self.p._matches("Wide Wide Wide", {(0, 4): self.a, (5, 9): False}, 0))
        self.assertEqual([x[2] for x in hits], [self.a, self.b])
        shift = self.env["_seven_shift"]
        self.assertEqual(shift({(0, 4): self.b}, 0, 0, 3), {(3, 7): self.b})
        self.assertEqual(shift({(0, 4): self.b}, 2, 1, 0), {})

    def test_stale_suggestion(self):
        editor = Field("Wi")
        w = watcher(editor)
        w.revision = 8
        self.p._select_composer_suggestion(w, self.a, 0, 2, 7)
        self.assertEqual(str(editor.text), "Wi")

    def test_same_text_other_dialog_or_account(self):
        self.p._stash(0, 42, "  Wide ", {(2, 6): self.b})
        self.assertIs(self.p._wire_for(0, 42, "Wide")[(0, 4)], self.b)
        self.assertEqual(self.p._wire_for(0, 41, "Wide"), {})
        self.assertEqual(self.p._wire_for(1, 42, "Wide"), {})
        with patch.object(time, "monotonic", return_value=time.monotonic() + 200):
            self.assertEqual(self.p._wire_for(0, 42, "Wide"), {})

    def test_incomplete_or_separated_wide_emoji(self):
        for rows in ([(0, 2, 31)], [(0, 2, 31), (3, 5, 32)], [(0, 2, 32), (2, 4, 31)]):
            self.assertFalse(self.p._owned_groups(0, rows))
        self.assertEqual(len(self.p._owned_groups(0, [(0, 2, 31), (2, 4, 32)])), 1)

    def test_real_id_notifications_and_deletion(self):
        m = NS(message="private body", entities=doubles.JList([TL_messageEntityCustomEmoji(0, 93)]),
               peer_id=NS(channel_id=88), media=object())
        self.p._message_notification(1, 0, [-3, 10, m, -88, 0, 0, False])
        self.p._message_notification(1, 0, [-4, 10, m, -89, 0, 0, False])
        self.p._message_notification(1, 0, [-5, -4, m, -88, 0, 0, False])
        self.p._message_notification(1, 0, [-6, 21, m, -88, 0, 0, True])
        self.p._books.clear()
        book = self.p._book(0)
        self.assertEqual(set(book.records), {(-88, 10), (-89, 10)})
        self.assertNotIn("private body", book.path.read_text())
        self.p._message_notification(3, 0, [doubles.JList([10]), 88, False])
        self.assertEqual(set(book.records), {(-89, 10)})
        m.entities = doubles.JList()
        self.p._index_owner(0, -89, 10, m)
        self.assertFalse(book.records)

    def test_registry_actions_only_edit_in_active_chat(self):
        dialogs, opened, scrolled = [], [], []

        class Dialog:
            def __init__(self, _activity):
                pass

            def set_title(self, title):
                self.title = title

            def set_items(self, labels, callback):
                self.labels, self.select = labels, callback

            def set_negative_button(self, *_):
                pass

            def show(self):
                dialogs.append(self)

        owner = NS(entities=doubles.JList([TL_messageEntityCustomEmoji(0, 93)]))
        msg = NS(getId=lambda: 67, getDialogId=lambda: 42, isOutOwner=lambda: True,
                 canEditMessage=lambda chat: True, messageOwner=owner)
        editor = NS(getEditingMessageObject=lambda: None, hasAudioToSend=lambda: False)
        chat = NS(getCurrentAccount=lambda: 0, getDialogId=lambda: 42, getParentActivity=object,
                  messages=doubles.JList([NS(), msg]), messagesDict=[{67: msg}],
                  getChatActivityEnterView=lambda: editor, getCurrentChat=lambda: None,
                  JA=NS(startEditingMessageObject=opened.append),
                  scrollToMessageId=lambda *args: scrolled.append(args))
        self.env["get_last_fragment"] = lambda: chat
        with patch.dict(sys.modules, {"ui.alert": NS(AlertDialogBuilder=Dialog)}):
            self.p._open_registry()
            self.assertEqual(len(dialogs), 1, self.logs)
            self.assertIn("#67", dialogs[0].labels[0])
            dialogs[0].select(None, 0)
            dialogs[1].select(None, 0)
            self.assertEqual(opened, [msg])
            chat.messagesDict[0].clear()
            dialogs[1].select(None, 0)
            self.assertEqual(scrolled, [(67, 0, True, 0, True, 0)])
            self.env["get_last_fragment"] = lambda: object()
            dialogs[1].select(None, 1)
            self.assertEqual(len(scrolled), 1)
            self.assertEqual(len(opened), 1)

    def test_boxed_false_for_server_edit_and_deletion(self):
        boxed_false = NS(booleanValue=lambda: False)
        msg = NS(getId=lambda: 77, getDialogId=lambda: 42, editingMessage="Wide",
                 editingMessageEntities=doubles.JList())
        self.p._stash(0, 42, "Wide", {(0, 4): self.b})
        self.p._prepare_native_edit(NS(thisObject=NS(), args=[msg, boxed_false]), ("native_edit", 1))
        self.assertEqual(msg.editingMessage, "🙂")
        owner = NS(entities=msg.editingMessageEntities)
        self.p._message_notification(1, 0, [-1, 77, owner, 42, 0, 0, boxed_false])
        self.assertIn((42, 77), self.p._book(0).records)
        self.p._message_notification(3, 0, [doubles.JList([77]), 0, boxed_false])
        self.assertFalse(self.p._book(0).records)

    def test_malformed_registry_and_limit(self):
        b = self.p._book(0)
        b.path.write_text("{bad")
        self.p._books.clear()
        b = self.p._book(0)
        self.assertFalse(b.records)
        with patch.dict(self.env, {"_SEVEN_LIMIT": 3}):
            for i in range(1, 7):
                b.track(3, i, [[1, 3, "B", "Wide", "b", [93]]], False, False)
            self.assertEqual(list(b.records), [(3, 4), (3, 5), (3, 6)])
        self.assertFalse(list(b.path.parent.glob("*.tmp")))

    def test_edit_round_trip_with_other_custom_emoji_and_literal(self):
        # The preferred source is different from what was sent.
        self.p._book(0).touch(self.b, True)
        value = doubles.RichText("🙂🙂 Wide 🙂")
        entities = doubles.JList()
        for a, doc in ((0, 31), (2, 32), (10, 999)):
            value.setSpan(Emoji(doc), a, a+2, 33)
            entities.add(TL_messageEntityCustomEmoji(a, doc))
        bold = object()
        value.setSpan(bold, 0, 9, 33)
        msg = NS(getDialogId=lambda: 42, getId=lambda: 91, isOutOwner=lambda: True,
                 messageOwner=NS(message=str(value), entities=entities))
        param = NS(args=[value])
        self.p._restore_edit_field(NS(getEditingMessageObject=lambda: msg), param)
        edited = param.args[0]
        self.assertEqual(str(edited), "Wide Wide 🙂")
        self.assertEqual(str(value), "🙂🙂 Wide 🙂")
        result = self.p._convert_entities(edited, 0)
        self.assertEqual(str(result), str(value))
        self.assertEqual(result.getSpanEnd(bold), 9)
        self.assertEqual(self.env["_seven_doc_spans"](result), [(0, 2, 31), (2, 4, 32), (10, 12, 999)])

    def test_edit_preserves_an_existing_plain_alias_without_any_emoji(self):
        value = doubles.RichText("Wide")
        msg = NS(getDialogId=lambda: 42, getId=lambda: 92, isOutOwner=lambda: True,
                 messageOwner=NS(message=str(value), entities=doubles.JList()))
        param = NS(args=[value])
        self.p._restore_edit_field(NS(getEditingMessageObject=lambda: msg), param)
        choices = self.p._draft_choices(param.args[0], 0)
        self.assertEqual(choices, {(0, 4): False})
        self.assertIsNone(self.p._convert_entities(param.args[0], 0, choices))
        self.assertEqual(value.spans, [])

    def test_backspace_restores_code_but_native_clear_stays_empty(self):
        for native_clear in (True, False):
            with self.subTest(native_clear=native_clear):
                editor = Field("Wide")
                w = watcher(editor)
                old = editor.getText()
                mark, image = Marker("seven_tv_emote", "A|a"), doubles.ReplacementSpan()
                w.spans = [mark, image]
                for span in w.spans:
                    old.setSpan(span, 0, 4, 33)
                self.p._markers[id(mark)] = self.a
                self.p._visuals[id(image)] = image
                self.p._capture_emote_backspace(w, old, 0, 4, 0)
                self.assertIsNotNone(w.pending_literal)
                if native_clear:
                    editor.text = doubles.RichText("")
                else:
                    old.replace(0, 4, "")
                self.p._restore_emote_code(w, editor.text)
                self.assertEqual(str(editor.text), "" if native_clear else "Wide")
                self.assertEqual(w.choices, {} if native_clear else {(0, 4): False})

    def test_plain_messages_and_code_are_left_alone(self):
        self.assertIsNone(self.p._convert_entities(doubles.RichText("Wide"), 0))
        self.assertEqual(self.p._wire_replacements(0, "Wide", None, {}), [])
        self.assertEqual(self.p._wire_replacements(0, "Wide", doubles.JList([TL_messageEntityCode()]),
                                                  {(0, 4): self.b}), [])

    def _caption_editor(self, text="", kind="viewer"):
        p = self.p
        p.__dict__.pop("_decorate", None)  # exercise real span removal and rendering
        p._suggestions = False
        p._previews = {}
        p._load_preview = lambda _: None
        p._caption_frames = getattr(p, "_caption_frames", [])
        p._panels = {}
        p._media_accounts = {}
        editor = Field(text)
        w = self.env["_ComposerWatcher"](p, editor, 0)
        w.uid, w.dialog, w.caption_kind = self.users[0], 42, kind
        p._editors[id(editor)] = w
        p._decorate(w, editor.text)
        self.assertFalse(self.logs)
        return w, editor

    def _backspace_tag(self, w, editor):
        old = editor.text
        end = old.length()
        start = end - 4
        image = doubles.ReplacementSpan()
        old.setSpan(image, start, end, 33)
        w.spans.append(image)
        self.p._visuals[id(image)] = image
        w.beforeTextChanged(old, start, 4, 0)
        old.replace(start, end, "")
        w.onTextChanged(old, start, 4, 0)
        w.afterTextChanged(old)
        self.assertFalse(self.logs)
        self.assertIs(w.choices[start, end], False)
        self.assertEqual(str(old.subSequence(start, end)), "Wide")

    def _set_caption(self, w, editor, value):
        old, new = editor.text, doubles.RichText(value)
        w.beforeTextChanged(old, 0, old.length(), new.length())
        editor.text = new
        w.onTextChanged(new, 0, old.length(), new.length())
        w.afterTextChanged(new)
        self.assertFalse(self.logs)

    def _entity_copy(self, value):
        controller, box = object(), [value]
        self.p._media_accounts[id(controller)] = 0
        self.env["_EntitiesHook"](self.p).before_hooked_method(NS(thisObject=controller, args=[box, False]))
        self.assertFalse(self.logs)
        return box[0]

    def test_caption_backspace_done_then_send_without_custom_entity(self):
        src, viewer = self._caption_editor("Wide")
        dst, sheet = self._caption_editor(kind="sheet")
        self._backspace_tag(src, viewer)
        # Native setText can copy a live Android Annotation by reference.
        self._set_caption(dst, sheet, viewer.text)
        self.assertEqual(dst.choices, {(0, 4): False})
        self.assertEqual(self.p._read_markers(viewer.text, 0), {(0, 4): False})
        saved = self._entity_copy(viewer.text)
        self.assertIsNot(saved, viewer.text)
        self._set_caption(dst, sheet, saved)
        self._set_caption(src, viewer, saved)
        self.assertEqual(str(sheet.text), "Wide")
        self.assertEqual(self.env["_seven_doc_spans"](self._entity_copy(sheet.text)), [])
        self.p._stash(0, 42, "Wide", {(0, 4): self.b})
        info = NS(caption="Wide", originalPhotoEntry=NS(caption=saved), entities=None)
        args = [NS(getCurrentAccount=lambda: 0), doubles.JList([info]), 42]
        self.p._prepare_media_submission(NS(args=args))
        self.assertEqual(args[1].get(0).caption, "Wide")
        self.assertIsNone(args[1].get(0).entities)
        # No upload or second tap even without cached documents.
        self.p._account_cache(0)["emotes"].clear()
        self.p._bind_caption = lambda *_: dst
        self.p._ensure_uploaded = lambda *_: self.fail("attempted to upload literal")
        self.p._check_caption(NS(thisObject=NS(), setResult=lambda _: self.fail("send was blocked")), False)
        self.assertEqual(self.p._wire_for(0, 42, "Wide"), {(0, 4): False})

    def test_caption_mixed_identical_tags_keep_only_the_selected_emoji(self):
        self.p._book(0).touch(self.b, True)
        src, viewer = self._caption_editor("😀 Wide Wide")
        self._backspace_tag(src, viewer)
        saved = self._entity_copy(viewer.text)
        self.assertEqual(str(saved), "😀 🙂 Wide")
        self.assertEqual(self.env["_seven_doc_spans"](saved), [(3, 5, 93)])
        self.assertEqual(self.p._read_markers(saved, 0), {(6, 10): False})
        dst, sheet = self._caption_editor(kind="sheet")
        self._set_caption(dst, sheet, saved)
        again = self._entity_copy(sheet.text)
        self.assertEqual(str(again), str(saved))
        self.assertEqual(self.env["_seven_doc_spans"](again), [(3, 5, 93)])
        self.assertEqual(self.p._draft_choices(sheet.text, 0, dst.choices), {(6, 10): False})

    def test_caption_plain_string_handoff_is_scoped_to_done_and_first_photo(self):
        src, viewer = self._caption_editor("  Wide")
        dst, sheet = self._caption_editor(kind="sheet")
        self._backspace_tag(src, viewer)
        wrapper = NS(getEditText=lambda: viewer)
        container = NS(editText=wrapper)
        provider = NS(getPhotoIndex=lambda _: 0, getSelectedCount=lambda: 2)
        owner = NS(placeProvider=provider, getCaptionView=lambda: container, currentAccount=0,
                   getCurrentIndex=lambda: 8, getDialogId=lambda: 42, parentChatActivity=NS())
        done = self.env["_CaptionCommitHook"](self.p, False)
        apply = self.env["_CaptionCommitHook"](self.p, True)
        done.before_hooked_method(NS(thisObject=container))
        self._set_caption(src, viewer, "  Wide")
        self.assertEqual(src.choices, {(2, 6): False})
        apply.before_hooked_method(NS(thisObject=owner))
        self._set_caption(dst, sheet, "Wide")
        self.assertEqual(dst.choices, {(0, 4): False})
        dst.dialog = 500
        self._set_caption(dst, sheet, "Wide")
        self.assertFalse(dst.choices)
        dst.dialog = 42
        apply.after_hooked_method(None)
        done.after_hooked_method(None)
        self.assertEqual(self.p._caption_frames, [])
        self._set_caption(dst, sheet, "Wide")
        self.assertFalse(dst.choices)
        self.assertIs(self.p._read_markers(sheet.text, 0)[0, 4], self.a)
        provider.getPhotoIndex = lambda _: 1
        apply.before_hooked_method(NS(thisObject=owner))
        self._set_caption(dst, sheet, "Wide")
        self.assertFalse(dst.choices)
        apply.after_hooked_method(None)

    def test_caption_ime_commit_and_deliberate_reselection(self):
        w, editor = self._caption_editor("Wide")
        self._backspace_tag(w, editor)
        w.beforeTextChanged(editor.text, 0, 4, 4)
        editor.text.spans.clear()
        w.onTextChanged(editor.text, 0, 4, 4)
        w.afterTextChanged(editor.text)
        self.assertEqual(w.choices, {(0, 4): False})
        self.p._insert_composer_emote(w, editor, 0, 4, self.b)
        self.assertIs(w.choices[0, 4], self.b)
        self.assertEqual(self.env["_seven_doc_spans"](self._entity_copy(editor.text)), [(0, 2, 93)])

    def test_caption_literal_has_priority_over_duplicate_preview_markers(self):
        for order in (True, False):
            value = doubles.RichText("Wide")
            marks = [Marker("seven_tv_literal", "Wide"), Marker("seven_tv_emote", "A|a")]
            for m in (marks if order else reversed(marks)):
                value.setSpan(m, 0, 4, 33)
            self.assertEqual(self.p._draft_choices(value, 0), {(0, 4): False})
            self.assertIsNone(self.p._convert_entities(value, 0, {(0, 4): self.a}))

    def test_late_thumbnail_does_not_reopen_literal_caption(self):
        w, editor = self._caption_editor("Wide")
        self._backspace_tag(w, editor)
        self.p._previews["A"] = object()
        changes, rows = [], []
        self.p._decorate = lambda *a, **k: changes.append(a)
        self.p._bind_composer_suggestion_preview = rows.append
        w.suggestion_popup = NS(isShowing=lambda: False)
        w.suggestion_records = [{"emote": self.a}, {"emote": self.b}]
        self.p._refresh_composer_preview("A")
        self.assertFalse(changes)
        self.assertFalse(rows)
        w.suggestion_popup = NS(isShowing=lambda: True)
        self.p._refresh_composer_preview("B")
        self.assertEqual(rows, [{"emote": self.b}])
        self.assertEqual(w.choices, {(0, 4): False})

    def test_document_cached_caption_entities_remapped(self):
        self.p._stash(0, 42, "😀 Wide tail", {(3, 7): self.b})
        bold = NS(offset=8, length=4)
        args = [NS(getCurrentAccount=lambda: 0), None, None, None, "😀 Wide tail",
                doubles.JList([bold]), "application/octet-stream", 42]
        self.p._prepare_document_submission(NS(args=args), True)
        self.assertEqual(args[4], "😀 🙂 tail")
        self.assertEqual([e.offset for e in args[5]._items], [3, 6])
        self.assertEqual(bold.offset, 8)

    def test_album_copy_and_unchanged_other_entry(self):
        first, second = NS(caption="Wide", entities=None), NS(caption="hello", entities=None)
        self.p._stash(0, 42, "Wide", {(0, 4): self.b})
        args = [NS(getCurrentAccount=lambda: 0), doubles.JList([first, second]), 42]
        self.p._prepare_media_submission(NS(args=args))
        self.assertEqual(first.caption, "Wide")
        self.assertEqual(args[1].get(0).caption, "🙂")
        self.assertEqual(args[1].get(0).entities.get(0).document_id, 93)
        self.assertEqual(args[1].get(1).caption, "hello")

    def test_media_preflight_coalesces_without_sending(self):
        editor = Field("Wide")
        w = watcher(editor)
        self.p._account_cache(0)["emotes"].clear()
        self.p._bind_caption = lambda *_: w
        callbacks, seen = [], []
        self.p._ensure_uploaded = lambda account, e, cb: callbacks.append(cb)
        param = NS(thisObject=NS(), setResult=seen.append)
        for _ in range(2):
            self.p._check_caption(param, False)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(seen, [True, True])
        callbacks.pop()(None)
        self.assertFalse(self.p._caption_jobs)
        self.assertEqual(len(seen), 2)

    def test_delayed_edit_cancel_and_double_tap(self):
        editor = Field("Wide")
        w = watcher(editor)
        self.p._editors[id(editor)] = w
        self.p._account_cache(0)["emotes"].clear()
        callbacks, sent = [], []
        msg = NS(getId=lambda: 21)
        view = NS(messageEditText=editor, getParentFragment=lambda: NS(getDialogId=lambda: 42),
                  getEditingMessageObject=lambda: msg, doneEditingMessage=lambda: sent.append(True))
        self.p._ensure_uploaded = lambda account, e, cb: callbacks.append(cb)
        for _ in range(2):
            self.assertTrue(self.p._defer_send(view, (), True))
        self.assertEqual(len(callbacks), 1)
        w.revision += 1
        callbacks[0](None)
        self.assertFalse(sent)
        self.assertFalse(self.p._pending)

    def test_corrupt_range_is_rejected(self):
        with self.assertRaises(ValueError):
            self.p._convert_wire(0, "Wide", None, [(0, 4, self.a), (1, 3, self.b)])


if __name__ == "__main__":
    unittest.main()
