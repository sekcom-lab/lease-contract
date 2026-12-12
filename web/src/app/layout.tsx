import type { Metadata, Viewport } from "next";
import { Sarabun } from "next/font/google";
import "./globals.css";
import { AppShell } from "@/components/AppShell";

const sarabun = Sarabun({
  subsets: ["thai", "latin"],
  weight: ["300", "400", "500", "600", "700"],
  variable: "--font-sarabun",
  display: "swap",
});

export const metadata: Metadata = {
  title: {
    default: "สัญญาเช่าดิจิทัล — Lease Contract Platform",
    template: "%s | สัญญาเช่าดิจิทัล",
  },
  description:
    "ระบบจัดทำสัญญาเช่าคอนโด บ้าน และทาวน์โฮม พร้อมภาพแนบท้ายลายน้ำ ลงนาม OTP อิเล็กทรอนิกส์ และสร้างไฟล์ PDF ภาษาไทยอัตโนมัติ",
  manifest: "/manifest.json",
  applicationName: "สัญญาเช่าดิจิทัล",
  appleWebApp: {
    capable: true,
    statusBarStyle: "default",
    title: "สัญญาเช่า",
  },
  formatDetection: {
    telephone: false,
  },
  icons: {
    icon: [
      { url: "/icons/icon-192x192.png", sizes: "192x192", type: "image/png" },
      { url: "/icons/icon-512x512.png", sizes: "512x512", type: "image/png" },
    ],
    apple: [
      {
        url: "/icons/apple-touch-icon.png",
        sizes: "180x180",
        type: "image/png",
      },
    ],
  },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  maximumScale: 5,
  viewportFit: "cover",
  themeColor: "#1e3a5f",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="th" className={sarabun.variable}>
      <body className="font-sans min-h-screen bg-slate-50 text-slate-900">
        <AppShell>{children}</AppShell>
      </body>
    </html>
  );
}
