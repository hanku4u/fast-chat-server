import { type InjectionKey, reactive } from "vue";
import type { MessageItem } from "../lib/timeline";

/** What the composer of a timeline (main or thread) is doing: replying or editing. */
export interface ComposerTarget {
  replyTo: MessageItem | null;
  editing: MessageItem | null;
  reply(item: MessageItem): void;
  edit(item: MessageItem): void;
  clear(): void;
  focus: () => void;
}

export const COMPOSER: InjectionKey<ComposerTarget> = Symbol("composer");

export function createComposerTarget(): ComposerTarget {
  const target: ComposerTarget = reactive({
    replyTo: null,
    editing: null,
    focus: () => {},
    reply(item: MessageItem) {
      target.editing = null;
      target.replyTo = item;
      target.focus();
    },
    edit(item: MessageItem) {
      target.replyTo = null;
      target.editing = item;
      target.focus();
    },
    clear() {
      target.replyTo = null;
      target.editing = null;
    },
  });
  return target;
}
