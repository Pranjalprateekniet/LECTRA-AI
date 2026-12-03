"use client";

import React, { useEffect, useRef, useState } from "react";
import { ChatMessage, CitationItem, Playlist } from "@/types/api";
import { api } from "@/lib/api";
import { findFirstValidCitation, isValidCitation } from "@/lib/citations";
import {
  clearChatStorage,
  loadChatHistory,
  loadSelectedCitation,
  saveChatHistory,
  saveSelectedCitation,
} from "@/lib/chatStorage";
import {
  loadSelectedPlaylistId,
  saveSelectedPlaylistId,
} from "@/lib/playlistStorage";
import { ChatMessageBubble } from "./ChatMessageBubble";
import { YouTubePlayerPanel } from "./YouTubePlayerPanel";
import {
  AlertCircleIcon,
  BotIcon,
  PlayIcon,
  SendIcon,
  SparklesIcon,
  TrashIcon,
} from "./Icons";

interface ChatInterfaceProps {
  playlists: Playlist[];
  defaultPlaylistId: string | null;
  onSelectPlaylist?: (playlistId: string) => void;
}

const STARTER_QUESTIONS = [
  {
    title: "N Meetings in One Room",
    query: "How do you select the maximum number of non-overlapping meetings?",
  },
  {
    title: "Job Sequencing Problem",
    query: "What is the greedy strategy and time complexity for Job Sequencing?",
  },
  {
    title: "Fractional Knapsack",
    query: "How does the Fractional Knapsack algorithm work and what is its time complexity?",
  },
  {
    title: "Binary Search Fundamentals",
    query: "How does binary search work, and what are its time complexity and edge cases?",
  },
];

export { isValidCitation, findFirstValidCitation };

let messageSeq = 0;
export function generateMessageId(prefix: "user" | "assistant"): string {
  messageSeq += 1;
  return `${prefix}-${Date.now()}-${messageSeq}`;
}

export function ChatInterface({
  playlists,
  defaultPlaylistId,
  onSelectPlaylist,
}: ChatInterfaceProps) {
  const [isHydrated, setIsHydrated] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>(() => {
    if (typeof window === "undefined") return [];
    return loadChatHistory();
  });
  const [inputQuery, setInputQuery] = useState("");
  const [selectedPlaylistId, setSelectedPlaylistId] = useState<string | "ALL">(() => {
    if (defaultPlaylistId) return defaultPlaylistId;
    if (typeof window !== "undefined") {
      const saved = loadSelectedPlaylistId();
      if (saved) return saved;
    }
    return "ALL";
  });
  const [prevDefaultId, setPrevDefaultId] = useState(defaultPlaylistId);
  if (defaultPlaylistId !== prevDefaultId) {
    setPrevDefaultId(defaultPlaylistId);
    if (defaultPlaylistId) {
      setSelectedPlaylistId(defaultPlaylistId);
    }
  }

  const [isLoading, setIsLoading] = useState(false);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [lastFailedQuery, setLastFailedQuery] = useState<string | null>(null);

  // Active Video Player Selection
  const [selectedCitation, setSelectedCitation] = useState<CitationItem | null>(() => {
    if (typeof window === "undefined") return null;
    const saved = loadSelectedCitation();
    if (saved) return saved;
    const history = loadChatHistory();
    for (let i = history.length - 1; i >= 0; i--) {
      if (history[i].role === "assistant" && history[i].citations) {
        const firstValid = findFirstValidCitation(history[i].citations!);
        if (firstValid) return firstValid;
      }
    }
    return null;
  });

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const isUserNearBottomRef = useRef<boolean>(true);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const playerSectionRef = useRef<HTMLDivElement>(null);
  const activeRequestIdRef = useRef<number>(0);
  const abortControllerRef = useRef<AbortController | null>(null);

  // Hydrate chat history and citation state from localStorage on client mount
  useEffect(() => {
    const storedMessages = loadChatHistory();
    if (storedMessages.length > 0) {
      setMessages(storedMessages);
      const storedCitation = loadSelectedCitation();
      if (storedCitation) {
        setSelectedCitation(storedCitation);
      } else {
        for (let i = storedMessages.length - 1; i >= 0; i--) {
          if (storedMessages[i].role === "assistant" && storedMessages[i].citations) {
            const firstValid = findFirstValidCitation(storedMessages[i].citations!);
            if (firstValid) {
              setSelectedCitation(firstValid);
              break;
            }
          }
        }
      }
    }
    setIsHydrated(true);
  }, []);

  // Persist messages only AFTER initial hydration has completed (and avoid writing on every token)
  useEffect(() => {
    if (!isHydrated || isLoading) return;
    saveChatHistory(messages);
  }, [messages, isHydrated, isLoading]);

  // Persist selectedCitation only AFTER initial hydration has completed
  useEffect(() => {
    if (!isHydrated) return;
    saveSelectedCitation(selectedCitation);
  }, [selectedCitation, isHydrated]);

  // Track whether user has manually scrolled away from bottom
  const handleMessagesScroll = () => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    isUserNearBottomRef.current = distanceFromBottom < 80;
  };

  // Auto-scroll to latest message only if user hasn't scrolled up
  useEffect(() => {
    if (!isUserNearBottomRef.current) return;
    messagesEndRef.current?.scrollIntoView({ behavior: isLoading ? "auto" : "smooth" });
  }, [messages, isLoading]);

  // Abort active stream on unmount
  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  const handleSelectCitation = (citation: CitationItem) => {
    setSelectedCitation(citation);
    // On mobile & tablet (< 1024px), smoothly scroll the stacked video player into view
    if (typeof window !== "undefined" && window.innerWidth < 1024) {
      playerSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  };

  const handleCancelGeneration = () => {
    if (!isLoading) return;
    activeRequestIdRef.current += 1;
    abortControllerRef.current?.abort();
    abortControllerRef.current = null;
    setMessages((prev) =>
      prev.map((m) =>
        m.isStreaming
          ? {
              ...m,
              isStreaming: false,
              content: m.content || "Generation stopped.",
            }
          : m
      )
    );
    setIsLoading(false);
  };

  const handleSend = async (queryText?: string) => {
    const q = (queryText !== undefined ? queryText : inputQuery).trim();
    if (!q || isLoading) return;

    setErrorBanner(null);
    setLastFailedQuery(null);
    if (queryText === undefined) {
      setInputQuery("");
    }
    isUserNearBottomRef.current = true;

    const playlistScope = selectedPlaylistId === "ALL" ? null : selectedPlaylistId;
    const userMsg: ChatMessage = {
      id: generateMessageId("user"),
      role: "user",
      content: q,
      timestamp: new Date().toISOString(),
      playlist_id: playlistScope,
    };

    const assistantMsgId = generateMessageId("assistant");
    const placeholderAssistantMsg: ChatMessage = {
      id: assistantMsgId,
      role: "assistant",
      content: "",
      status: "answered",
      citations: [],
      timestamp: new Date().toISOString(),
      playlist_id: playlistScope,
      isStreaming: true,
    };

    setMessages((prev) => [...prev, userMsg, placeholderAssistantMsg]);
    setIsLoading(true);

    const currentRequestId = ++activeRequestIdRef.current;
    abortControllerRef.current?.abort();
    const controller = new AbortController();
    abortControllerRef.current = controller;

    try {
      await api.streamAnswer(
        {
          query: q,
          playlist_id: playlistScope,
        },
        {
          onToken: (delta) => {
            if (currentRequestId !== activeRequestIdRef.current) return;
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId ? { ...m, content: m.content + delta } : m
              )
            );
          },
          onComplete: (response) => {
            if (currentRequestId !== activeRequestIdRef.current) return;

            const decoratedCitations: CitationItem[] = (response.citations || []).map((c) => ({
              ...c,
              message_id: assistantMsgId,
            }));

            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantMsgId
                  ? {
                      ...m,
                      content: response.answer || m.content,
                      status: response.status,
                      citations: decoratedCitations,
                      isStreaming: false,
                    }
                  : m
              )
            );

            // Automatic video selection after every completed answer
            const firstValid = findFirstValidCitation(decoratedCitations);
            setSelectedCitation(firstValid);
          },
        },
        controller.signal
      );
    } catch (err: unknown) {
      if (currentRequestId !== activeRequestIdRef.current) {
        return;
      }
      if (err instanceof Error && err.name === "AbortError") {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  isStreaming: false,
                  content: m.content || "Generation stopped.",
                }
              : m
          )
        );
        return;
      }

      const errDetail = err instanceof Error ? err.message : "Failed to generate answer";
      setErrorBanner(errDetail);
      setLastFailedQuery(q);
      setMessages((prev) =>
        prev
          .map((m) => (m.id === assistantMsgId ? { ...m, isStreaming: false } : m))
          .filter((m) => !(m.id === assistantMsgId && !m.content.trim()))
      );
    } finally {
      if (currentRequestId === activeRequestIdRef.current) {
        abortControllerRef.current = null;
        setIsLoading(false);
      }
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleClearHistory = () => {
    if (messages.length === 0) return;
    if (window.confirm("Are you sure you want to clear the conversation history?")) {
      activeRequestIdRef.current += 1;
      abortControllerRef.current?.abort();
      abortControllerRef.current = null;
      setMessages([]);
      setSelectedCitation(null);
      setErrorBanner(null);
      setLastFailedQuery(null);
      setIsLoading(false);
      clearChatStorage();
    }
  };

  const handleScopeChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const nextId = e.target.value;
    setSelectedPlaylistId(nextId);
    saveSelectedPlaylistId(nextId);
    onSelectPlaylist?.(nextId);
  };

  const activePlaylist = playlists.find((p) => p.id === selectedPlaylistId);

  return (
    <div className="flex flex-col flex-1 min-h-0 bg-[#111111] border border-[#292929] rounded-xl overflow-hidden min-w-0 w-full shadow-xs">
      {/* Top Filter & Control Bar */}
      <div className="px-3 sm:px-4 py-2 border-b border-[#292929] bg-[#111111] flex flex-wrap items-center justify-between gap-2 sm:gap-2.5 min-w-0 shrink-0">
        {/* Left: Playlist Scope Selector */}
        <div className="flex items-center gap-2 min-w-0 flex-1 sm:flex-initial">
          <label
            htmlFor="playlist-scope-select"
            className="text-[11px] font-medium text-[#929292] uppercase tracking-wider shrink-0"
          >
            Scope:
          </label>
          <div className="relative min-w-0 flex-1 sm:flex-initial">
            <select
              id="playlist-scope-select"
              value={selectedPlaylistId}
              onChange={handleScopeChange}
              className="w-full sm:w-auto text-xs bg-[#181818] border border-[#292929] rounded-md px-2.5 py-1.5 sm:py-1 text-[#F5F5F5] focus:outline-none focus:border-[#444] font-medium sm:max-w-[260px] md:max-w-[320px] truncate min-h-[34px] sm:min-h-0"
            >
              <option value="ALL">All Indexed Playlists</option>
              {playlists.map((pl) => (
                <option key={pl.id} value={pl.id}>
                  {pl.title || "Untitled Playlist"} ({pl.video_count} videos)
                </option>
              ))}
            </select>
          </div>

          {activePlaylist && (
            <span className="hidden xl:inline text-[11px] text-[#626262] font-mono truncate shrink-0">
              {activePlaylist.video_count} videos
            </span>
          )}
        </div>

        {/* Right: Actions */}
        <div className="flex items-center gap-1.5 sm:gap-2 shrink-0">
          {selectedCitation && (
            <button
              type="button"
              onClick={() =>
                playerSectionRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" })
              }
              className="lg:hidden text-xs text-[#F5F5F5] px-2 py-1 rounded-md border border-[#292929] bg-[#181818] hover:bg-[#202020] transition-colors flex items-center gap-1.5 font-medium min-h-[34px]"
              title="Jump to Lecture Video Player"
            >
              <PlayIcon className="w-3 h-3 text-emerald-400" />
              <span>Video</span>
            </button>
          )}

          {messages.length > 0 && (
            <button
              onClick={handleClearHistory}
              className="text-xs text-[#929292] hover:text-[#F5F5F5] px-2 py-1 rounded-md border border-[#292929] hover:bg-[#181818] transition-colors flex items-center gap-1.5 font-mono min-h-[34px] sm:min-h-0"
              title="Clear Chat"
              aria-label="Clear Chat"
            >
              <TrashIcon className="w-3 h-3" />
              <span className="hidden sm:inline">Clear</span>
            </button>
          )}

          <div className="flex items-center gap-1.5 text-[11px] font-mono text-[#929292] bg-[#181818] px-2 py-1 rounded-md border border-[#292929] min-h-[34px] sm:min-h-0">
            <SparklesIcon className="w-3 h-3 text-[#929292] shrink-0" />
            <span className="hidden sm:inline">Groq GPT-OSS-120B</span>
          </div>
        </div>
      </div>

      {/* Main Split-Screen Workspace (Stacked on < 1024px, Two-Column on >= 1024px) */}
      <div className="flex-1 flex flex-col lg:flex-row lg:overflow-hidden min-h-0 min-w-0 w-full">
        {/* LEFT / TOP PANEL: Chat Interface (50% on desktop) */}
        <div className="w-full lg:w-1/2 flex flex-col h-[56dvh] min-h-[360px] max-h-[540px] md:h-[52dvh] md:max-h-[580px] lg:h-full lg:max-h-none lg:min-h-0 border-b lg:border-b-0 lg:border-r border-[#292929] bg-[#0E0E0E] min-w-0">
          {/* Scrollable Conversation History */}
          <div
            ref={scrollContainerRef}
            onScroll={handleMessagesScroll}
            className="flex-1 overflow-y-auto overflow-x-hidden p-3 sm:p-4 space-y-3 min-w-0 min-h-0"
          >
            {/* Empty State */}
            {messages.length === 0 && (
              <div className="max-w-lg w-full mx-auto py-4 sm:py-6 text-center space-y-4 sm:space-y-5 min-w-0">
                <div className="w-10 h-10 rounded-md bg-[#181818] border border-[#292929] flex items-center justify-center mx-auto text-[#929292]">
                  <BotIcon className="w-5 h-5" />
                </div>

                <div className="space-y-1 px-1">
                  <h3 className="text-sm font-semibold text-[#F5F5F5]">
                    Lectra Revision Chatbot
                  </h3>
                  <p className="text-xs text-[#929292] max-w-sm mx-auto leading-relaxed">
                    Ask questions about your lectures. Answers cite exact timestamps.
                    Click any citation to load the video in the lecture player.
                  </p>
                </div>

                {/* Quick Starter Chips */}
                <div className="space-y-2 pt-1 min-w-0">
                  <span className="text-[10px] font-medium text-[#626262] uppercase tracking-wider block">
                    Example revision queries
                  </span>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-left w-full min-w-0">
                    {STARTER_QUESTIONS.map((item, idx) => (
                      <button
                        key={idx}
                        onClick={() => handleSend(item.query)}
                        className="w-full p-2.5 rounded-md bg-[#181818] border border-[#292929] hover:border-[#383838] hover:bg-[#202020] transition-colors group text-left min-w-0"
                      >
                        <div className="text-xs font-medium text-[#F5F5F5] group-hover:text-white transition-colors truncate">
                          {item.title}
                        </div>
                        <div className="text-[11px] text-[#929292] line-clamp-2 mt-0.5 leading-snug">
                          {item.query}
                        </div>
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            )}

            {/* Message List */}
            {messages.map((msg) => (
              <ChatMessageBubble
                key={msg.id}
                message={msg}
                selectedCitation={selectedCitation}
                onSelectCitation={handleSelectCitation}
              />
            ))}

            {/* Error Banner with Retry */}
            {errorBanner && (
              <div className="flex items-center gap-2 p-2.5 rounded-md bg-[#181818] border border-[#292929] text-xs text-[#F5F5F5] min-w-0">
                <AlertCircleIcon className="w-4 h-4 shrink-0 text-rose-400" />
                <span className="flex-1 break-words">{errorBanner}</span>
                {lastFailedQuery && !isLoading && (
                  <button
                    type="button"
                    onClick={() => handleSend(lastFailedQuery)}
                    className="px-2 py-1 rounded bg-[#202020] hover:bg-[#292929] border border-[#383838] text-[11px] font-mono text-[#F5F5F5] shrink-0 transition-colors"
                  >
                    Retry
                  </button>
                )}
                <button
                  onClick={() => {
                    setErrorBanner(null);
                    setLastFailedQuery(null);
                  }}
                  className="text-[#626262] hover:text-[#F5F5F5] text-xs font-mono ml-1 shrink-0"
                  aria-label="Dismiss error"
                >
                  ✕
                </button>
              </div>
            )}

            <div ref={messagesEndRef} />
          </div>

          {/* Compact Bottom Message Input Bar */}
          <div className="p-2.5 sm:p-3 border-t border-[#292929] bg-[#111111] min-w-0 shrink-0">
            <div className="flex gap-2 items-end sm:items-center min-w-0">
              <div className="relative flex-1 min-w-0">
                <textarea
                  ref={textareaRef}
                  value={inputQuery}
                  onChange={(e) => setInputQuery(e.target.value)}
                  onKeyDown={handleKeyDown}
                  placeholder="Ask a question about your revision lectures..."
                  rows={1}
                  disabled={isLoading}
                  className="w-full resize-none px-3 py-2 rounded-md bg-[#181818] border border-[#292929] focus:border-[#444] text-[#F5F5F5] text-sm placeholder-[#626262] outline-none transition-colors disabled:opacity-50 min-h-[40px] sm:min-h-[38px] max-h-[96px]"
                />
              </div>

              {isLoading ? (
                <button
                  type="button"
                  onClick={handleCancelGeneration}
                  className="px-3.5 py-2 rounded-md bg-[#202020] hover:bg-[#292929] border border-[#383838] text-[#F5F5F5] font-medium text-xs transition-colors flex items-center justify-center gap-1.5 shrink-0 shadow-xs min-h-[40px] min-w-[44px] sm:min-h-[38px]"
                  title="Stop generating"
                  aria-label="Stop generating"
                >
                  <span className="w-2.5 h-2.5 rounded-[2px] bg-[#F5F5F5] shrink-0" />
                  <span className="hidden sm:inline">Stop</span>
                </button>
              ) : (
                <button
                  onClick={() => handleSend()}
                  disabled={!inputQuery.trim()}
                  className="px-3.5 py-2 rounded-md bg-[#F5F5F5] hover:bg-[#E5E5E5] disabled:bg-[#202020] disabled:text-[#626262] text-[#0A0A0A] font-medium text-xs transition-colors flex items-center justify-center gap-1.5 shrink-0 shadow-xs min-h-[40px] min-w-[44px] sm:min-h-[38px]"
                  title="Send query (Enter)"
                  aria-label="Send query"
                >
                  <SendIcon className="w-4 h-4 sm:w-3.5 sm:h-3.5" />
                  <span className="hidden sm:inline">Send</span>
                </button>
              )}
            </div>
            <p className="hidden sm:block text-[10px] text-[#626262] text-center mt-1 font-mono">
              Press <kbd className="px-1 py-0.2 rounded bg-[#181818] border border-[#292929] text-[#929292]">Enter</kbd> to send, <kbd className="px-1 py-0.2 rounded bg-[#181818] border border-[#292929] text-[#929292]">Shift + Enter</kbd> for new line
            </p>
          </div>
        </div>

        {/* RIGHT / BOTTOM PANEL: Embedded YouTube Lecture Player (50% on desktop) */}
        <div
          ref={playerSectionRef}
          className="w-full lg:w-1/2 lg:h-full min-h-0 p-3 sm:p-4 lg:overflow-y-auto bg-[#111111] min-w-0 flex flex-col"
        >
          <YouTubePlayerPanel selectedCitation={selectedCitation} />
        </div>
      </div>
    </div>
  );
}
