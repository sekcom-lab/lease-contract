"use client";

import { useParams } from "next/navigation";
import { ContractForm } from "@/components/ContractForm";

export default function EditContractPage() {
  const params = useParams<{ id: string }>();
  return <ContractForm mode="edit" contractId={params.id} />;
}
