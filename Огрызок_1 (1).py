import math
from rocketcea.cea_obj_w_units import CEA_Obj
from scipy.optimize import minimize_scalar
from rocketcea.cea_obj import add_new_fuel, add_new_oxidizer
import numpy as np
from Soplo_Table import find_nozzle_params

FUEL_NAME = "Kerosene"

OX_NAME = "LOX"

Pvac = 950e3    #Тяга в пустоте, [Н]

Pc = 9.0        #Давление в камере сгорания, [МПа]

Pa = 0.031      #Давление на выходе из сопла, [МПа]

K_FKS_FKR = 2.5 #Отношение плошади камеры сгорания к площади критического сечения

L_PR = 1.5      #Приведённая длина КС, [м]

K_R_1 = 0.8     #Отношение R_1 / R_кс (0.8 .. 1.2)
K_R_2 = 0.8     #Отношение R_2 / R_кр (0.8 .. 1.2)

CONE = True     #Выполнять сужающуюся часть радиусно-конической или просто радиусной
ALPHA_VX_DEG = 50.0     #Угол касательной в градусах (50 .. 80). Если выбрано построение без конуса, то значение будет вычислено далее

BETA_A_DEG = 9.5    #Угол касательной на выходе из сопла


def Km_optimization(Km: float, cea: CEA_Obj, Pc: float, Pa: float):
    eps = cea.get_eps_at_PcOvPe(Pc=Pc, MR=Km, PcOvPe=Pc/Pa)
    return -cea.get_Isp(Pc=Pc, MR=Km, eps=eps)

def main():
    cea = CEA_Obj(
        oxName=OX_NAME,
        fuelName=FUEL_NAME,
        isp_units="m/s",
        cstar_units="m/s",
        pressure_units="MPa",
        temperature_units="K",
        sonic_velocity_units="m/s",
        enthalpy_units="kJ/kg",
        density_units="kg/m^3",
        specific_heat_units="kJ/kg-K",        
    )

    res = minimize_scalar(Km_optimization, bounds=(0.5, 5), method="bounded", options={"xatol": 1e-4}, args=(cea, Pc, Pa))

    if res.success:
        Km_opt = res.x
        Isp_max = -res.fun
    else:
        raise ValueError("Не удалось найти экстремум в заданном диапазоне")
    print(Km_opt)
    print(Isp_max)

    eps_1 = cea.get_eps_at_PcOvPe(Pc=Pc, MR=Km_opt, PcOvPe=Pc/Pa)
    ErPhi = cea.get_eqratio(Pc=Pc, MR=Km_opt, eps=eps_1)[1]
    alpha_opt = 1 / ErPhi
    Beta = cea.get_Cstar(Pc=Pc, MR=Km_opt)
    m = Pvac / Isp_max
    F_kr = m * Beta / (Pc*1e6)
    F_ks = K_FKS_FKR * F_kr
    F_a = F_kr * eps_1
    d_kr = math.sqrt((4 / math.pi) * F_kr)
    d_ks = math.sqrt((4 / math.pi) * F_ks)
    d_a = math.sqrt((4 / math.pi) * F_a)

    dozvuk(F_ks, F_kr)

    D_a = d_a / d_kr

    _, k_a = cea.get_exit_MolWt_gamma(Pc=Pc, MR=Km_opt, eps=eps_1)

    BETA_M_RAD, Xa_otn = find_nozzle_params(k_a, D_a, 2 * BETA_A_DEG)

    Xa = Xa_otn * d_kr / 2

    svzvuk(d_kr / 2, d_a / 2, Xa, math.degrees(BETA_M_RAD), BETA_A_DEG)

    print(f"""
Давление в камере сгорания: {Pc:.3f}, [МПа]
Оптимальный коэффициент избытка окислителя: {alpha_opt:.3f}
Максимальный пустотный удельный импульс: {Isp_max:.3f}, [м/c]
Номинальный массовый расход топлива: {m:.3f}, [кг/с]
Диаметр критического сечения сопла: {d_kr*1000:.3f}, [мм]
Диаметр выходного сечения сопла: {d_a*1000:.3f}, [мм]
""")    

def dozvuk(F_ks: float, F_kr: float):
    r_kr = math.sqrt(F_kr / math.pi)
    r_ks = math.sqrt(F_ks / math.pi)

    R_1 = r_ks * K_R_1
    R_2 = r_kr * K_R_2

    delta_X = 0.0

    if CONE:
        ALPHA_VX_RAD = math.radians(ALPHA_VX_DEG)
        delta_X = (r_ks - (1 - math.cos(ALPHA_VX_RAD)) * (R_1 + R_2) - r_kr)*math.tan((math.pi / 2) - ALPHA_VX_RAD)
        if delta_X < 0.0:
                raise ValueError(f"Значение длины проекции конической части на ось камеры меньше нуля: {delta_X}")
        print(delta_X)

    else:
        ALPHA_VX_RAD = math.acos(1 - ((r_ks - r_kr) / (R_1 + R_2)))
        if math.degrees(ALPHA_VX_RAD) > 80 or math.degrees(ALPHA_VX_RAD) < 50:
            raise ValueError(f"Значение угла касательной выходит за пределы допустимых значений: {math.degrees(ALPHA_VX_RAD)}")
        print(math.degrees(ALPHA_VX_RAD))

    L_x = (R_1 + R_2) * math.sin(ALPHA_VX_RAD) + delta_X    #Длина сужающейся части сопла

    def TOR(x: float, a: float, b: float, c: float) -> float:
        p_1 = x*((a**2) * (b**2) + c**2)
        p_2 = ((x**3) * (b**2) / 3)
        p_3 = (a**2) * b * c  * ((math.asin(x / a)) + (x / a) * math.sqrt(1 - (x / a)**2))
        return p_1 - p_2 + p_3

    def CONE_V(r_ks:float, r1: float, delta_x: float, alpha: float) -> float:
        b1 = r_ks - r1*(1 - math.cos(alpha)) + math.tan(alpha) * r1 * math.sin(alpha)
        v1 = (math.tan(alpha) ** 2) * (((r1 * math.sin(alpha) + delta_x)**3) - ((r1 * math.sin(alpha))**3)) / 3
        v2 = math.tan(alpha) * b1 * (((r1 * math.sin(alpha) + delta_x)**2) - ((r1 * math.sin(alpha))**2))
        v3 = (b1**2) * delta_x
        return math.pi * (v1 - v2 + v3)

    V_1 = (TOR(R_1 * math.sin(ALPHA_VX_RAD), R_1, 1.0, r_ks - R_1)) * math.pi
    V_2 = (TOR(R_2 * math.sin(ALPHA_VX_RAD), R_2, -1.0, r_kr + R_2)) * math.pi
    V_suzh = V_1 + V_2  #Объём сужающейся части сопла
    if CONE:
        V_suzh += CONE_V(r_ks, R_1, delta_X, ALPHA_VX_RAD)
    print(V_1 / 1e9)
    print(V_2 / 1e9)
    print(V_suzh / 1e9)

    x_BOUND_1 = R_1 * math.sin(ALPHA_VX_RAD)
    x_BOUND_2 = x_BOUND_1 + delta_X

    r_BOUND_1 = math.sqrt(R_1**2 - x_BOUND_1**2) + (r_ks - R_1)
    r_BOUND_2 = -math.sqrt(R_2**2 - (x_BOUND_2 - L_x)**2) + (r_kr + R_2)
    """Координаты точек пересечения окружностей R_1 и R_2 с конической частью, отсчёт по x идёт от начала сужающейся части. Если конической части нет - координаты равны друг другу"""

    print(L_x)

    print(r_BOUND_1)
    print(r_BOUND_2)


    L_ks = (L_PR * F_kr - V_suzh) / F_ks    #Длина камеры сгорания, найденная по приведённой длине
    print(L_ks)


def svzvuk(r_kr: float, r_a: float, X_a: float, beta_m_deg: float, beta_a_deg: float):
    A = np.array(([1, 0, 0, 0],
                [1, X_a, X_a**2, X_a**3],
                [0, 1, 0, 0],
                [0, 1, 2 * X_a, 3 * X_a**2]), dtype=np.float64)

    b = np.array([r_kr, r_a, math.tan(math.radians(beta_m_deg)), math.tan(math.radians(beta_a_deg))], dtype=np.float64)

    a = np.linalg.solve(A, b.T)
    print(f"Полином кривой с/з части сопла:\n({a[0]:.4f}) + ({a[1]:.4f})x + ({a[2]:.4f})x^2 + ({a[3]:.4f})x^3")

if __name__ == "__main__":
    main()


