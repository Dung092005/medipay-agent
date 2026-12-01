export default function StaticLandingFallback() {
  return (
    <iframe
      title="MediPay landing page"
      src="/landing.html"
      style={{ display: "block", width: "100%", height: "100dvh", border: 0 }}
    />
  );
}
