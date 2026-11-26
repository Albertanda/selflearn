"use client";

import React from "react";

import MarkdownRenderer from "@/components/common/MarkdownRenderer";
import { sanitizeSubjectMarkdown } from "@/lib/subject-display";

type BoundaryProps = {content: string; className?: string; children: React.ReactNode};
type BoundaryState = {failed: boolean};

class SubjectTextBoundary extends React.Component<BoundaryProps, BoundaryState> {
  state: BoundaryState = {failed: false};

  static getDerivedStateFromError(): BoundaryState {
    return {failed: true};
  }

  componentDidUpdate(previous: BoundaryProps): void {
    if (previous.content !== this.props.content && this.state.failed) {
      this.setState({failed: false});
    }
  }

  render(): React.ReactNode {
    if (this.state.failed) {
      return (
        <pre
          className={`whitespace-pre-wrap break-words text-sm ${this.props.className ?? ""}`}
          data-testid="subject-text-fallback"
        >
          {this.props.content}
        </pre>
      );
    }
    return this.props.children;
  }
}

export default function SubjectTextRenderer({
  content,
  className = "",
  variant = "default",
}: {
  content: string;
  className?: string;
  variant?: "default" | "compact" | "prose" | "trace";
}) {
  return (
    <div className={`subject-text-renderer min-w-0 ${className}`} data-testid="subject-text-renderer">
      <SubjectTextBoundary content={content}>
        <MarkdownRenderer
          content={sanitizeSubjectMarkdown(content)}
          variant={variant}
          subjectTypography
          enableMath
          disableImages
          allowHtml={false}
          enableMermaid={false}
        />
      </SubjectTextBoundary>
    </div>
  );
}
