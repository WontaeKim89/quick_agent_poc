"use client";

import { useState, useRef, useEffect } from "react";
import {
  SidebarInset,
  SidebarProvider,
  SidebarTrigger,
  Sidebar,
  SidebarContent,
  SidebarHeader,
} from "@/components/ui/sidebar";
import { Separator } from "@/components/ui/separator";
import { Button } from "@/components/ui/button";
import { ArrowUpIcon, MessagesSquare, PlusIcon, Trash2Icon, Sparkles, Lightbulb, Code, User, Copy, RotateCcw, Check } from "lucide-react";
import { cn } from "@/lib/utils";

interface Message {
  role: "user" | "assistant";
  content: string;
}

interface Chat {
  id: string;
  title: string;
  messages: Message[];
  createdAt: number;
  updatedAt: number;
}

// 테스트용 상수 (실제 운영에서는 인증 시스템에서 가져와야 함)
const TEST_USER_NO = "test-user-001";
const TEST_ROOM_ID = "test-room-001";

// 한화손해보험 공식 로고 컴포넌트
const HanwhaLogo = ({ className = "w-full h-full" }: { className?: string }) => (
  <svg viewBox="0 0 1920 541.53" className={className} xmlns="http://www.w3.org/2000/svg">
    {/* 한화 심볼 마크 - 오렌지 계열 */}
    <path d="M221.934 278.1c-7.5-68.298 64.056-123.088 159.84-122.329s179.563 56.69 187.063 124.9c7.492 68.343-64.01 123.043-159.821 122.283-95.785-.67-179.562-56.636-187.082-124.853m364.717 21.17c-8.65-84.674-105.048-154.03-215.299-154.953-110.306-.887-192.636 67.023-183.978 151.66 8.65 84.666 105.048 154.058 215.309 154.981 110.268.87 192.663-67.004 183.968-151.687" fill="#fbb584"/>
    <path d="M420.207 452.624c-54.302 56.817-141.491 61.485-194.698 10.53-53.217-50.918-52.312-138.207 2.035-194.933 54.32-56.736 141.519-61.44 194.69-10.531 53.19 50.955 52.303 138.244-2.027 194.934M218.995 266.429c-63.133 65.92-64.147 167.394-2.316 226.619 61.829 59.17 163.186 53.705 226.283-12.25 63.159-65.938 64.199-167.413 2.334-226.618-61.82-59.18-163.16-53.715-226.301 12.25" fill="#f89b6c"/>
    <path d="M224.767 54.025c112.965-42.305 224.645.507 249.47 95.63 24.845 95.188-46.601 206.65-159.548 248.938-112.966 42.378-224.673-.47-249.482-95.612-24.862-95.114 46.622-206.578 159.56-248.956M119.863 90.413C2.672 183.185-27.147 317.655 53.211 390.668c80.386 73.066 240.542 57.034 357.75-35.737 117.199-92.753 147.037-227.188 66.643-300.236-80.431-73.049-240.57-57.09-357.741 35.718" fill="#f37321"/>
    {/* Hanwha 텍스트 */}
    <path d="M856.416 166.22v210.058h-32.905v-110.79h-124.5v110.79H666.1V166.221h32.91v70.475h124.5V166.22z" fill="#1a1a1a"/>
    <path d="M935.395 376.278q-23.039-.001-36.47-12.888c-9.147-8.59-13.711-19.65-13.711-33.181v-11.242c0-13.715 4.564-24.862 13.711-33.457q13.431-13.164 36.47-13.164h85.832v-.823q0-25.228-27.694-25.228h-95.431v-27.97h94.884c19.741 0 34.823 5.03 45.246 15.082 10.598 9.69 15.905 23.767 15.905 42.233v55.668q0 21.386-14.535 33.729c-8.776 7.49-21.117 11.241-37.022 11.241zm60.056-75.961h-52.104c-16.823 0-25.229 7.133-25.229 21.391v5.212c0 14.078 8.406 21.112 25.23 21.112h52.103c17.18 0 25.776-7.034 25.776-21.112v-5.212c0-14.258-8.595-21.391-25.776-21.391" fill="#1a1a1a"/>
    <path d="M1150.383 218.325h32.361c20.475 0 36.565 5.944 48.264 17.823 11.698 11.888 17.551 28.426 17.551 49.634v90.496h-32.904v-88.85c0-13.164-2.566-22.763-7.682-28.793-6.401-7.857-15.629-11.793-27.694-11.793h-27.974c-11.703 0-20.84 3.936-27.423 11.793q-7.13 9.047-7.129 28.793v88.85h-32.905v-90.496c0-21.208 5.845-37.746 17.547-49.634 11.699-11.879 27.698-17.823 47.988-17.823" fill="#1a1a1a"/>
    <path d="M1400.207 355.166q-17.548 21.11-43.6 21.112h-20.293q-27.427 0-43.604-17.276-15.359-16.178-15.358-45.797v-94.88h32.635v95.156q.001 17.274 7.405 25.228c5.663 6.035 13.069 9.047 22.211 9.047h14.258c9.329 0 16.82-3.012 22.488-9.047 5.116-5.302 7.681-13.712 7.681-25.228v-95.156h32.358v95.156q.001 17.274 7.405 25.228c5.664 6.035 13.069 9.047 22.21 9.047h14.26c9.323 0 16.819-3.012 22.487-9.047 5.116-5.302 7.68-13.712 7.68-25.228v-95.156h32.635v94.88c0 19.745-5.306 35.013-15.905 45.797-10.793 11.517-25.415 17.276-43.88 17.276h-20.017c-17.004 0-31.358-7.04-43.056-21.112" fill="#1a1a1a"/>
    <path d="M1619.592 246.842c-11.703 0-20.842 3.936-27.423 11.793q-7.131 9.047-7.13 28.793v88.85h-32.905V165.67h32.906v62.254q14.256-9.6 32.633-9.599h32.358c20.474 0 36.565 5.944 48.263 17.823 11.699 11.888 17.552 28.426 17.552 49.634v90.496h-32.906v-88.85c0-13.164-2.564-22.763-7.681-28.793-6.4-7.857-15.63-11.793-27.693-11.793z" fill="#1a1a1a"/>
    <path d="M1793.178 376.278c-15.357 0-27.517-4.298-36.47-12.888-9.147-8.59-13.71-19.65-13.71-33.181v-11.242c0-13.715 4.563-24.862 13.71-33.457 8.953-8.776 21.113-13.164 36.47-13.164h85.832v-.823q-.002-25.228-27.693-25.228h-95.432v-27.97h94.884c19.74 0 34.823 5.03 45.246 15.082 10.598 9.69 15.905 23.767 15.905 42.233v55.668q0 21.386-14.535 33.729c-8.776 7.49-21.116 11.241-37.022 11.241zm60.056-75.961h-52.103c-16.828 0-25.23 7.133-25.23 21.391v5.212c0 14.078 8.402 21.112 25.23 21.112h52.103c17.181 0 25.776-7.034 25.776-21.112v-5.212c0-14.258-8.595-21.391-25.776-21.391" fill="#1a1a1a"/>
  </svg>
);

// 예시 질문 데이터
const EXAMPLE_QUESTIONS = [
  {
    icon: Sparkles,
    question: "30대 맞벌이 부부에게 종합보험을 추천하는 화법을 만들어줘",
    color: "from-orange-500/20 to-amber-500/20"
  },
  {
    icon: Lightbulb,
    question: "고객이 보험료가 비싸다고 할 때 효과적으로 대응할 수 있는 화법을 알려줘",
    color: "from-amber-500/20 to-yellow-500/20"
  },
  {
    icon: Code,
    question: "자녀 교육비 걱정이 많은 40대 고객에게 적합한 보험 상담 시나리오를 작성해줘",
    color: "from-orange-400/20 to-red-400/20"
  }
];

export const Assistant = () => {
  const [chats, setChats] = useState<Chat[]>([]);
  const [currentChatId, setCurrentChatId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [isLoading, setIsLoading] = useState(false);
  const [isLoadingHistory, setIsLoadingHistory] = useState(false);
  const [copiedIndex, setCopiedIndex] = useState<number | null>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);

  // CosmosDB에서 대화 내역 가져오기
  const fetchRoomHistory = async (userNo: string, roomId: string): Promise<Message[]> => {
    try {
      const response = await fetch(
        `/db/get_room_history?user_no=${userNo}&room_id=${roomId}`,
        {
          method: 'GET',
          headers: {
            'Content-Type': 'application/json',
          },
        }
      );

      if (!response.ok) {
        const errorText = await response.text();
        console.error(`History fetch failed (${response.status}):`, errorText);
        return [];
      }

      const data = await response.json();

      if (data.error) {
        console.error("Server returned error:", data.error);
        return [];
      }

      return data.messages || [];
    } catch (error) {
      console.error("Failed to fetch room history:", error);
      return [];
    }
  };

  // CosmosDB에서 채팅 히스토리 로드 (localStorage 제거)
  useEffect(() => {
    const loadHistory = async () => {
      setIsLoadingHistory(true);

      try {
        const serverMessages = await fetchRoomHistory(TEST_USER_NO, TEST_ROOM_ID);

        if (serverMessages.length > 0) {
          // 서버 데이터로 새로운 채팅 생성
          const serverChatId = `server-${TEST_ROOM_ID}`;
          const serverChat: Chat = {
            id: serverChatId,
            title: `💾 이전 대화 (${TEST_ROOM_ID})`,
            messages: serverMessages,
            createdAt: Date.now(),
            updatedAt: Date.now(),
          };

          setChats([serverChat]);

          // 서버 채팅을 자동 선택
          setCurrentChatId(serverChatId);
          setMessages(serverMessages);
        } else {
          // CosmosDB에 데이터가 없으면 빈 상태
          setChats([]);
        }
      } catch (error) {
        console.error("Failed to load server history:", error);
        // 서버 로드 실패 시 빈 상태 유지
        setChats([]);
      } finally {
        setIsLoadingHistory(false);
      }
    };

    loadHistory();
  }, []);

  // 채팅 히스토리 저장 (메모리만 사용, localStorage 제거)
  const saveChats = (updatedChats: Chat[]) => {
    setChats(updatedChats);
    // localStorage 저장 제거: CosmosDB만 사용
  };

  // 새 채팅 생성
  const createNewChat = () => {
    setCurrentChatId(null);
    setMessages([]);
    setInput("");
  };

  // 채팅 선택
  const selectChat = (chatId: string) => {
    const chat = chats.find((c) => c.id === chatId);
    if (chat) {
      setCurrentChatId(chatId);
      setMessages(chat.messages);
    }
  };

  // 채팅 삭제
  const deleteChat = (chatId: string, e: React.MouseEvent) => {
    e.stopPropagation();
    const updatedChats = chats.filter((c) => c.id !== chatId);
    saveChats(updatedChats);
    if (currentChatId === chatId) {
      if (updatedChats.length > 0) {
        const lastChat = updatedChats[updatedChats.length - 1];
        setCurrentChatId(lastChat.id);
        setMessages(lastChat.messages);
      } else {
        createNewChat();
      }
    }
  };

  // 채팅 제목 생성 (첫 번째 사용자 메시지에서)
  const generateChatTitle = (messages: Message[]): string => {
    const firstUserMessage = messages.find((m) => m.role === "user");
    if (firstUserMessage) {
      return firstUserMessage.content.slice(0, 30) + (firstUserMessage.content.length > 30 ? "..." : "");
    }
    return "New Chat";
  };

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  };

  useEffect(() => {
    scrollToBottom();
  }, [messages]);

  // 예시 질문 클릭 핸들러
  const handleExampleClick = (question: string) => {
    setInput(question);
  };

  // 메시지 복사 핸들러
  const handleCopy = async (content: string, index: number) => {
    try {
      await navigator.clipboard.writeText(content);
      setCopiedIndex(index);
      setTimeout(() => setCopiedIndex(null), 2000);
    } catch (error) {
      console.error("Failed to copy:", error);
    }
  };

  // 재시도 핸들러
  const handleRetry = (index: number) => {
    // 해당 메시지 이전까지의 메시지만 남기고 재전송
    const userMessageIndex = index - 1;
    if (userMessageIndex >= 0 && messages[userMessageIndex].role === "user") {
      const userMessage = messages[userMessageIndex].content;
      const messagesUntilUser = messages.slice(0, userMessageIndex);
      setMessages(messagesUntilUser);
      setInput(userMessage);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || isLoading) return;

    const userMessage = input.trim();
    setInput("");
    setIsLoading(true);

    // 새 채팅인 경우 ID 생성
    let chatId = currentChatId;
    if (!chatId) {
      chatId = `chat-${Date.now()}-${Math.random().toString(36).substring(2, 11)}`;
      setCurrentChatId(chatId);
    }

    // 사용자 메시지 추가
    const updatedMessages = [...messages, { role: "user" as const, content: userMessage }];
    setMessages(updatedMessages);

    try {
      console.log("[Assistant] API 호출 시작");

      const response = await fetch("/agent/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          messages: updatedMessages,
        }),
      });

      console.log("[Assistant] 응답 상태:", response.status);

      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
      }

      const reader = response.body!.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let assistantMessage = "";

      // 빈 assistant 메시지 추가
      const finalMessages = [...updatedMessages, { role: "assistant" as const, content: "" }];
      setMessages(finalMessages);

      while (true) {
        const { done, value } = await reader.read();
        if (done) {
          console.log("[Assistant] 스트림 종료");
          break;
        }

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        for (const line of lines) {
          if (line.startsWith("data: ")) {
            const jsonStr = line.substring(6).trim();
            if (!jsonStr) continue;

            try {
              const message = JSON.parse(jsonStr);
              console.log("[Assistant] 메시지:", message.type);

              if (message.type === "complete") {
                const text =
                  typeof message.content === "string"
                    ? message.content
                    : message.content?.message || "";

                assistantMessage = text;

                // 마지막 메시지 업데이트
                setMessages((prev) => {
                  const newMessages = [...prev];
                  newMessages[newMessages.length - 1].content = text;
                  return newMessages;
                });

                console.log("[Assistant] 텍스트 업데이트 완료");
              } else if (message.type === "content") {
                assistantMessage += message.content;

                // 마지막 메시지 업데이트
                setMessages((prev) => {
                  const newMessages = [...prev];
                  newMessages[newMessages.length - 1].content = assistantMessage;
                  return newMessages;
                });
              } else if (message.type === "status") {
                console.log("[Status]", message.content);
              } else if (message.type === "error") {
                throw new Error(message.content);
              }
            } catch (e) {
              console.error("Failed to parse SSE:", jsonStr, e);
            }
          }
        }
      }

      // 채팅 저장
      const finalMessagesWithResponse = [...updatedMessages, { role: "assistant" as const, content: assistantMessage }];
      const chatTitle = generateChatTitle(finalMessagesWithResponse);
      
      const updatedChats = chats.filter((c) => c.id !== chatId);
      const chat: Chat = {
        id: chatId!,
        title: chatTitle,
        messages: finalMessagesWithResponse,
        createdAt: chats.find((c) => c.id === chatId)?.createdAt || Date.now(),
        updatedAt: Date.now(),
      };
      saveChats([...updatedChats, chat]);
    } catch (error) {
      console.error("[Assistant] Error:", error);
      const errorMessages = [...updatedMessages, {
        role: "assistant" as const,
        content: "죄송합니다. 오류가 발생했습니다.",
      }];
      setMessages(errorMessages);
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <SidebarProvider>
      <div className="flex h-dvh w-full bg-background">
        <Sidebar className="border-r-2 border-sidebar-border/80">
          <SidebarHeader className="mb-2 border-b border-sidebar-border/50 bg-sidebar p-4">
            <div className="flex items-center gap-3">
              <div className="flex aspect-square size-12 items-center justify-center rounded-xl bg-white p-2 shadow-xl">
                <HanwhaLogo className="w-full h-full" />
              </div>
              <div className="flex flex-col gap-1 leading-none">
                <span className="font-bold text-lg text-sidebar-foreground">한화손해보험</span>
                <span className="text-xs text-sidebar-foreground/60">화법 생성 시스템</span>
              </div>
            </div>
          </SidebarHeader>
          <SidebarContent className="px-3 py-2 custom-scrollbar">
            <div className="flex flex-col gap-2">
              <Button
                variant="ghost"
                className="flex items-center justify-center gap-2 rounded-xl px-4 py-3 bg-gradient-to-r from-primary/10 to-accent/10 hover:from-primary/20 hover:to-accent/20 border border-primary/20 hover:border-primary/40 smooth-transition shadow-md hover:shadow-lg text-sidebar-foreground"
                onClick={createNewChat}
              >
                <PlusIcon className="size-4" />
                <span className="font-semibold">새 대화</span>
              </Button>
              <div className="flex-1 overflow-y-auto custom-scrollbar mt-2">
                {isLoadingHistory && chats.length === 0 ? (
                  <div className="text-sm text-sidebar-foreground/60 px-3 py-6 text-center">
                    <div className="typing-indicator flex gap-1 justify-center">
                      <span className="w-2 h-2 bg-primary rounded-full"></span>
                      <span className="w-2 h-2 bg-primary rounded-full"></span>
                      <span className="w-2 h-2 bg-primary rounded-full"></span>
                    </div>
                    <p className="mt-2">불러오는 중...</p>
                  </div>
                ) : chats.length === 0 ? (
                  <div className="text-sm text-sidebar-foreground/50 px-3 py-6 text-center">
                    <p className="font-medium">대화 내역 없음</p>
                    <p className="text-xs mt-1">새 대화를 시작하세요</p>
                  </div>
                ) : (
                  <div className="flex flex-col gap-1.5">
                    {chats
                      .sort((a, b) => b.updatedAt - a.updatedAt)
                      .map((chat) => (
                        <div
                          key={chat.id}
                          className={cn(
                            "group flex items-center gap-3 rounded-lg px-3 py-3 text-sm smooth-transition cursor-pointer",
                            currentChatId === chat.id
                              ? "bg-sidebar-accent shadow-lg border border-primary/30"
                              : "hover:bg-sidebar-accent/60 border border-transparent hover:border-sidebar-border/50"
                          )}
                          onClick={() => selectChat(chat.id)}
                        >
                          <MessagesSquare className={cn(
                            "size-4 shrink-0",
                            currentChatId === chat.id ? "text-primary" : "text-sidebar-foreground/50"
                          )} />
                          <span className={cn(
                            "flex-1 truncate text-left",
                            currentChatId === chat.id
                              ? "text-sidebar-foreground font-semibold"
                              : "text-sidebar-foreground/80 font-medium"
                          )}>
                            {chat.title}
                          </span>
                          <Button
                            variant="ghost"
                            size="icon"
                            className="h-7 w-7 shrink-0 opacity-0 group-hover:opacity-100 smooth-transition hover:bg-destructive/20 hover:text-destructive rounded-lg"
                            onClick={(e) => deleteChat(chat.id, e)}
                          >
                            <Trash2Icon className="size-3.5" />
                          </Button>
                        </div>
                      ))}
                  </div>
                )}
              </div>
            </div>
          </SidebarContent>
        </Sidebar>
        <SidebarInset className="bg-background">
          <header className="flex h-16 shrink-0 items-center gap-3 border-b border-border/70 px-6 backdrop-blur-sm bg-background/95 shadow-sm relative">
            <SidebarTrigger className="hover:bg-secondary/80 smooth-transition rounded-lg" />
            <Separator orientation="vertical" className="mr-2 h-6 bg-border/50" />
            {/* 절대 중앙 정렬을 위한 absolute positioning */}
            <div className="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2">
            </div>
          </header>

          <div className="flex h-[calc(100vh-4rem)] flex-col">
            {/* 메시지 영역 */}
            <div className="flex-1 overflow-y-auto px-4 py-6 custom-scrollbar">
              {messages.length === 0 ? (
                <div className="flex h-full items-center justify-center px-4">
                  <div className="w-full max-w-3xl text-center space-y-8">
                    {/* 헤더 */}
                    <div className="space-y-4">
                      <div className="mx-auto w-40 h-40 rounded-3xl bg-white flex items-center justify-center p-6 shadow-2xl">
                        <HanwhaLogo className="w-full h-full" />
                      </div>
                      <h2 className="text-4xl font-bold text-foreground space-y-2">
                        <div>안녕하세요 <span className="bg-gradient-to-r from-primary via-orange-400 to-primary bg-clip-text text-transparent font-bold">한화손해보험 화법 생성 Agent</span>입니다</div>
                      </h2>
                      <p className="text-muted-foreground text-lg">
                        무엇을 도와드릴까요?
                      </p>
                    </div>

                    {/* 예시 질문 카드 */}
                    <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mt-8">
                      {EXAMPLE_QUESTIONS.map((example, index) => {
                        const IconComponent = example.icon;
                        return (
                          <button
                            key={index}
                            onClick={() => handleExampleClick(example.question)}
                            className="suggestion-card rounded-xl p-5 text-center group"
                          >
                            <div className="flex flex-col items-center gap-3">
                              <div className={`w-10 h-10 rounded-lg bg-gradient-to-br ${example.color} flex items-center justify-center group-hover:scale-110 transition-transform duration-300`}>
                                <IconComponent className="size-5 text-primary" />
                              </div>
                              <p className="text-sm text-foreground/90 leading-relaxed line-clamp-3 group-hover:text-foreground transition-colors">
                                {example.question}
                              </p>
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                </div>
              ) : (
                <div className="mx-auto max-w-4xl space-y-6">
                  {messages.map((message, index) => (
                    <div
                      key={index}
                      className={`flex gap-3 message-enter ${
                        message.role === "user" ? "flex-row-reverse" : "flex-row"
                      }`}
                    >
                      {/* 아바타 아이콘 */}
                      <div className={`flex-shrink-0 ${
                        message.role === "user"
                          ? "w-9 h-9 rounded-full bg-gradient-to-br from-primary to-accent flex items-center justify-center shadow-lg"
                          : "w-9 h-9 rounded-full ai-avatar flex items-center justify-center shadow-xl"
                      }`}>
                        {message.role === "user" ? (
                          <User className="size-5 text-primary-foreground" />
                        ) : (
                          <svg viewBox="0 0 600 500" className="size-6 ai-avatar-inner" xmlns="http://www.w3.org/2000/svg">
                            <path d="M221.934 278.1c-7.5-68.298 64.056-123.088 159.84-122.329s179.563 56.69 187.063 124.9c7.492 68.343-64.01 123.043-159.821 122.283-95.785-.67-179.562-56.636-187.082-124.853m364.717 21.17c-8.65-84.674-105.048-154.03-215.299-154.953-110.306-.887-192.636 67.023-183.978 151.66 8.65 84.666 105.048 154.058 215.309 154.981 110.268.87 192.663-67.004 183.968-151.687" fill="white" fillOpacity="0.9"/>
                            <path d="M420.207 452.624c-54.302 56.817-141.491 61.485-194.698 10.53-53.217-50.918-52.312-138.207 2.035-194.933 54.32-56.736 141.519-61.44 194.69-10.531 53.19 50.955 52.303 138.244-2.027 194.934M218.995 266.429c-63.133 65.92-64.147 167.394-2.316 226.619 61.829 59.17 163.186 53.705 226.283-12.25 63.159-65.938 64.199-167.413 2.334-226.618-61.82-59.18-163.16-53.715-226.301 12.25" fill="white" fillOpacity="0.75"/>
                            <path d="M224.767 54.025c112.965-42.305 224.645.507 249.47 95.63 24.845 95.188-46.601 206.65-159.548 248.938-112.966 42.378-224.673-.47-249.482-95.612-24.862-95.114 46.622-206.578 159.56-248.956M119.863 90.413C2.672 183.185-27.147 317.655 53.211 390.668c80.386 73.066 240.542 57.034 357.75-35.737 117.199-92.753 147.037-227.188 66.643-300.236-80.431-73.049-240.57-57.09-357.741 35.718" fill="white"/>
                          </svg>
                        )}
                      </div>

                      {/* 메시지 버블 */}
                      <div className="flex flex-col gap-1.5 max-w-[80%]">
                        <span className={`text-xs font-semibold ${
                          message.role === "user"
                            ? "text-right text-muted-foreground"
                            : "text-left text-muted-foreground"
                        }`}>
                          {message.role === "user" ? "Me" : "AI Assistant"}
                        </span>
                        <div
                          className={`rounded-2xl px-5 py-4 shadow-md smooth-transition ${
                            message.role === "user"
                              ? "bg-gradient-to-br from-primary via-primary to-accent text-primary-foreground shadow-xl border border-primary/30"
                              : "bg-card/80 backdrop-blur-sm border border-border/60 shadow-lg"
                          }`}
                        >
                          <div className="whitespace-pre-wrap break-words text-sm leading-relaxed">
                            {message.content || (
                              <div className="typing-indicator flex gap-1.5 py-1">
                                <span className="w-2 h-2 bg-primary rounded-full"></span>
                                <span className="w-2 h-2 bg-primary rounded-full"></span>
                                <span className="w-2 h-2 bg-primary rounded-full"></span>
                              </div>
                            )}
                          </div>
                        </div>

                        {/* AI 메시지 액션 버튼 */}
                        {message.role === "assistant" && message.content && (
                          <div className="flex gap-1 mt-1">
                            <Button
                              variant="ghost"
                              size="icon"
                              className="h-8 w-8 rounded-lg hover:bg-secondary/80 smooth-transition"
                              onClick={() => handleCopy(message.content, index)}
                              title="복사"
                            >
                              {copiedIndex === index ? (
                                <Check className="size-4 text-green-500" />
                              ) : (
                                <Copy className="size-4 text-muted-foreground hover:text-foreground" />
                              )}
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              className="h-8 w-8 rounded-lg hover:bg-secondary/80 smooth-transition"
                              onClick={() => handleRetry(index)}
                              title="재시도"
                            >
                              <RotateCcw className="size-4 text-muted-foreground hover:text-foreground" />
                            </Button>
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                  <div ref={messagesEndRef} />
                </div>
              )}
            </div>

            {/* 입력 영역 */}
            <div className="sticky bottom-0 border-t border-border/70 backdrop-blur-md bg-background/95 p-6 shadow-2xl">
              <form onSubmit={handleSubmit} className="mx-auto max-w-4xl">
                <div className="relative flex items-center gap-3 rounded-2xl bg-card/50 backdrop-blur-sm px-5 py-3.5 shadow-xl border-2 border-border/50 focus-within:border-primary/40 focus-within:shadow-2xl smooth-transition">
                  <input
                    type="text"
                    value={input}
                    onChange={(e) => setInput(e.target.value)}
                    placeholder="메시지를 입력하세요..."
                    className="flex-1 bg-transparent outline-none placeholder:text-muted-foreground/60 text-sm text-foreground"
                    disabled={isLoading}
                  />
                  <Button
                    type="submit"
                    size="icon"
                    className="size-11 rounded-xl bg-gradient-to-br from-primary via-primary to-accent hover:from-primary/90 hover:via-primary/90 hover:to-accent/90 smooth-transition shadow-xl disabled:opacity-50 disabled:cursor-not-allowed disabled:shadow-none hover:scale-105"
                    disabled={isLoading || !input.trim()}
                  >
                    <ArrowUpIcon className="size-5" />
                  </Button>
                </div>
                {isLoading && (
                  <p className="text-xs text-muted-foreground text-center mt-3 flex items-center justify-center gap-2">
                    <span className="inline-block w-1 h-1 bg-primary rounded-full animate-pulse"></span>
                    AI가 응답을 생성하는 중...
                  </p>
                )}
              </form>
            </div>
          </div>
        </SidebarInset>
      </div>
    </SidebarProvider>
  );
};
