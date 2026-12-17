import type { ComponentType } from "react";
import { BrowserRouter, Navigate, NavLink, Route, Routes } from "react-router-dom";
import type { Role } from "./api/jwt";
import { useAuth } from "./auth/context";
import { ApprovalQueue } from "./components/ApprovalQueue";
import Login from "./pages/Login";
import { DoctorsSlots, OpsBrief } from "./pages/admin";
import { Invoices } from "./pages/billing";
import { CriticalAlerts, EncounterView } from "./pages/doctor";
import { LabQueue } from "./pages/lab";
import { BedsWards, RecordVitals, TriageAssistant } from "./pages/nurse";
import { BookAppointment, MyAppointments, MyBills, MyResults, PatientAssistant } from "./pages/patient";
import { PharmacyQueue, Stock } from "./pages/pharmacy";
import { CheckIn, RegisterPatient, SearchPatients, TodaysAppointments } from "./pages/reception";

interface Screen {
  path: string;
  label: string;
  component: ComponentType;
  roles: Role[];
}

/** Role-based screens: the nav shows only screens allowed for the signed-in role (docs/06 §2). */
const SCREENS: Screen[] = [
  { path: "/book", label: "Book appointment", component: BookAppointment, roles: ["patient"] },
  { path: "/my-appointments", label: "My appointments", component: MyAppointments, roles: ["patient"] },
  { path: "/my-bills", label: "My bills", component: MyBills, roles: ["patient"] },
  { path: "/my-results", label: "My results", component: MyResults, roles: ["patient"] },
  { path: "/assistant", label: "Assistant", component: PatientAssistant, roles: ["patient"] },

  { path: "/today", label: "Appointments", component: TodaysAppointments, roles: ["receptionist"] },
  { path: "/register", label: "Register patient", component: RegisterPatient, roles: ["receptionist", "admin"] },
  { path: "/patients", label: "Search patients", component: SearchPatients, roles: ["receptionist", "admin"] },
  { path: "/checkin", label: "Check-in / walk-in", component: CheckIn, roles: ["receptionist"] },

  { path: "/vitals", label: "Record vitals", component: RecordVitals, roles: ["nurse"] },
  { path: "/triage", label: "Triage assistant", component: TriageAssistant, roles: ["nurse"] },

  { path: "/encounter", label: "Encounters", component: EncounterView, roles: ["doctor"] },
  { path: "/alerts", label: "Critical alerts", component: CriticalAlerts, roles: ["doctor"] },

  { path: "/lab-queue", label: "Lab work queue", component: LabQueue, roles: ["lab_technician"] },

  { path: "/pharmacy-queue", label: "Verification queue", component: PharmacyQueue, roles: ["pharmacist"] },
  { path: "/stock", label: "Stock", component: Stock, roles: ["pharmacist", "admin"] },

  { path: "/invoices", label: "Invoices & claims", component: Invoices, roles: ["billing_officer"] },

  { path: "/ops-brief", label: "Operations brief", component: OpsBrief, roles: ["admin"] },
  { path: "/beds", label: "Beds & wards", component: BedsWards, roles: ["nurse", "admin"] },
  { path: "/doctors", label: "Doctors & slots", component: DoctorsSlots, roles: ["admin"] },

  {
    path: "/approvals",
    label: "Approval queue",
    component: ApprovalQueue,
    roles: ["doctor", "pharmacist", "billing_officer", "nurse"],
  },
];

export default function App() {
  const { claims, logout } = useAuth();
  if (!claims) return <Login />;

  const screens = SCREENS.filter((s) => s.roles.includes(claims.role));
  const home = screens[0]?.path ?? "/";

  return (
    <BrowserRouter>
      <header className="topbar">
        <strong>Smart Hospital</strong>
        <span className="small">
          {claims.username ?? claims.sub} · <span className="badge">{claims.role.replace(/_/g, " ")}</span> · session ends{" "}
          {new Date(claims.exp * 1000).toLocaleTimeString()}
        </span>
        <button className="secondary" onClick={() => logout()}>
          Sign out
        </button>
      </header>
      <div className="layout">
        <nav className="sidebar">
          {screens.map((s) => (
            <NavLink key={s.path} to={s.path}>
              {s.label}
            </NavLink>
          ))}
        </nav>
        <main>
          <Routes>
            {screens.map((s) => (
              <Route key={s.path} path={s.path} element={<s.component />} />
            ))}
            <Route path="*" element={<Navigate to={home} replace />} />
          </Routes>
        </main>
      </div>
    </BrowserRouter>
  );
}
