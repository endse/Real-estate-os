/** A whole-page message: not found, or something broke. It names no product and no business. */
export function Notice({
  title,
  text,
  children,
}: {
  title: string;
  text: string;
  children: React.ReactNode;
}) {
  return (
    <main className="mx-auto my-[12vh] w-[min(32rem,calc(100vw-1.5rem))] overflow-hidden rounded-lg bg-sheet shadow-card">
      <div className="day-ground p-6 sm:p-8">
        <h1 className="page-title">{title}</h1>
      </div>
      <div className="flex flex-col items-start gap-4 p-6 sm:p-8">
        <p>{text}</p>
        {children}
      </div>
    </main>
  );
}
