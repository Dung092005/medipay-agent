"use client";

import { useCallback, useState } from "react";
import { useReviewQueue } from "../../../components/admin/review-context";
import { VbplDiscovery } from "../../../components/admin/vbpl-discovery";
import { VbplIngestModal } from "../../../components/admin/vbpl-ingest-modal";
import type { VbplIngestJob } from "../../../lib/api";
import "./vbpl.css";

export default function VbplPage() {
  const { refreshReviews } = useReviewQueue();
  const [ingestDocIds, setIngestDocIds] = useState<string[] | null>(null);
  const [ingestJob, setIngestJob] = useState<VbplIngestJob | null>(null);
  const [reloadToken, setReloadToken] = useState(0);

  const closeModal = useCallback(() => {
    setIngestDocIds(null);
  }, []);

  const openIngest = useCallback((ids: string[]) => {
    setIngestJob(null);
    setIngestDocIds(ids);
  }, []);

  const openExistingJob = useCallback((job: VbplIngestJob) => {
    setIngestJob(job);
    setIngestDocIds(job.items.map((item) => item.doc_id));
  }, []);

  const handleJobChange = useCallback((job: VbplIngestJob) => {
    setIngestJob(job);
    if (job.status === "succeeded" || job.status === "partial") {
      setReloadToken((token) => token + 1);
      void refreshReviews();
    }
  }, [refreshReviews]);

  return (
    <main className="vbpl-page">
      <VbplDiscovery
        onIngest={openIngest}
        onOpenJob={openExistingJob}
        reloadToken={reloadToken}
      />
      {ingestDocIds ? (
        <VbplIngestModal
          docIds={ingestDocIds}
          job={ingestJob}
          onJobChange={handleJobChange}
          onClose={closeModal}
        />
      ) : null}
      {ingestJob && !ingestDocIds ? (
        <button
          className="vbpl-reopen-button"
          type="button"
          onClick={() => setIngestDocIds(ingestJob.items.map((item) => item.doc_id))}
          aria-label="Mở lại tiến trình nạp dữ liệu"
        >
          {ingestJob.status === "succeeded" || ingestJob.status === "partial" || ingestJob.status === "failed"
            ? "Xem kết quả nạp"
            : "Mở tiến trình nạp"}
          <span aria-hidden="true">↗</span>
        </button>
      ) : null}
    </main>
  );
}
