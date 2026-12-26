import { Suspense } from "react";
import { CredentialsForm } from "@/components/credentials-form";
import { SignInProblem } from "@/components/sign-in-problem";

export default function Login() {
  return (
    <CredentialsForm mode="login">
      <Suspense fallback={null}>
        <SignInProblem />
      </Suspense>
    </CredentialsForm>
  );
}
